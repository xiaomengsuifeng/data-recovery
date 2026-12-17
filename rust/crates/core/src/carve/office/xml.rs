use super::*;
use roxmltree::{Document, ParsingOptions};

const TYPES: &str = "http://schemas.openxmlformats.org/package/2006/content-types";
const RELS: &str = "http://schemas.openxmlformats.org/package/2006/relationships";
const REL_TYPE: &str = "application/vnd.openxmlformats-package.relationships+xml";
const DOCUMENT: &str =
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml";
const BOOK: &str = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml";
const DECK: &str =
    "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml";
const SLIDE: &str = "application/vnd.openxmlformats-officedocument.presentationml.slide+xml";
pub(super) const MANIFEST: &str = "[Content_Types].xml";
const ROOT: &str = "_rels/.rels";

fn macros(s: &str) -> bool {
    let folded = s.to_ascii_lowercase();
    ["macroenabled", "vbaproject", "vbadata", "macrosheet"]
        .iter()
        .any(|k| folded.contains(k))
}

fn text(bytes: Vec<u8>) -> Result<String> {
    let little = bytes.starts_with(&[0xff, 0xfe]);
    if little || bytes.starts_with(&[0xfe, 0xff]) {
        if !bytes.len().is_multiple_of(2) {
            return Err(INVALID);
        }
        let words: Vec<_> = bytes[2..]
            .as_chunks::<2>()
            .0
            .iter()
            .map(|&pair| {
                if little {
                    u16::from_le_bytes(pair)
                } else {
                    u16::from_be_bytes(pair)
                }
            })
            .collect();
        return String::from_utf16(&words).map_err(|_| INVALID);
    }
    String::from_utf8(bytes).map_err(|_| INVALID)
}

fn parse<'a>(s: &'a str, stop: &dyn Fn() -> bool) -> Result<Document<'a>> {
    if s.contains("<!DOCTYPE") {
        return Err(INVALID);
    }
    let doc = Document::parse_with_options(
        s,
        ParsingOptions {
            allow_dtd: false,
            nodes_limit: 300_000,
            ..Default::default()
        },
    )
    .map_err(|_| INVALID)?;
    let mut parents = Vec::with_capacity(128);
    let mut count = 0;
    for (i, node) in doc.descendants().enumerate() {
        if i % 1024 == 0 && stop() {
            return Err(Error::Cancelled);
        }
        if !node.is_element() {
            continue;
        }
        let parent = node.parent_element();
        while parents.last().copied() != parent {
            parents.pop().ok_or(INVALID)?;
        }
        parents.push(node);
        count += 1;
        if count > 100_000 || parents.len() > 128 {
            return Err(INVALID);
        }
    }
    Ok(doc)
}

fn relationships(
    doc: &Document<'_>,
    files: &BTreeMap<String, Entry<'_>>,
    path: &str,
) -> Result<Option<String>> {
    let root = doc.root_element();
    if !root.has_tag_name((RELS, "Relationships")) {
        return Err(INVALID);
    }
    let mut ids = BTreeSet::new();
    let mut main = None;
    let parent = path.rsplit_once("/_rels/").map(|x| x.0);
    for n in root.children().filter(|n| n.is_element()) {
        let id = n.attribute("Id").ok_or(INVALID)?;
        let kind = n.attribute("Type").ok_or(INVALID)?;
        let target = n.attribute("Target").ok_or(INVALID)?;
        let mode = n.attribute("TargetMode").unwrap_or("Internal");
        if !n.has_tag_name((RELS, "Relationship"))
            || id.is_empty()
            || !ids.insert(id)
            || kind.is_empty()
            || macros(kind)
            || target.is_empty()
            || !matches!(mode, "Internal" | "External")
        {
            return Err(INVALID);
        }
        if mode == "Internal" {
            let mut components = vec![];
            if !target.starts_with('/')
                && let Some(parent) = parent
            {
                components.extend(parent.split('/'));
            }
            for item in target.strip_prefix('/').unwrap_or(target).split('/') {
                if item == ".." {
                    components.pop().ok_or(INVALID)?;
                } else if safe(item) {
                    components.push(item);
                } else {
                    return Err(INVALID);
                }
            }
            if !files.contains_key(&components.join("/")) {
                return Err(INVALID);
            }
        }
        if path == ROOT
            && matches!(
                kind,
                "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
                    | "http://purl.oclc.org/ooxml/officeDocument/relationships/officeDocument"
            )
        {
            if mode != "Internal" || main.is_some() {
                return Err(INVALID);
            }
            main = Some(target.strip_prefix('/').unwrap_or(target).to_owned());
        }
    }
    Ok(main)
}

pub(super) fn package(
    files: &BTreeMap<String, Entry<'_>>,
    lane: &mut Lane,
    stop: &dyn Fn() -> bool,
    mut excerpt: Option<&mut String>,
) -> Result<&'static str> {
    let mut scratch = None;
    let manifest = text(files.get(MANIFEST).ok_or(INVALID)?.expand(
        lane,
        true,
        stop,
        &mut scratch,
    )?)?;
    let doc = parse(&manifest, stop)?;
    let root = doc.root_element();
    if !root.has_tag_name((TYPES, "Types")) {
        return Err(INVALID);
    }
    let (mut defaults, mut overrides) = (BTreeMap::new(), BTreeMap::new());
    for child in root.children().filter(|n| n.is_element()) {
        let ty = child.attribute("ContentType").ok_or(INVALID)?;
        if ty.is_empty() || ty.contains(char::is_whitespace) || macros(ty) {
            return Err(INVALID);
        }
        if child.has_tag_name((TYPES, "Default")) {
            let ext = child.attribute("Extension").ok_or(INVALID)?;
            if !safe(ext)
                || ext.contains(['.', '/'])
                || defaults.insert(ext.to_uppercase(), ty).is_some()
            {
                return Err(INVALID);
            }
        } else if child.has_tag_name((TYPES, "Override")) {
            let part = child
                .attribute("PartName")
                .and_then(|p| p.strip_prefix('/'))
                .ok_or(INVALID)?;
            if !files.contains_key(part) || overrides.insert(part.to_uppercase(), ty).is_some() {
                return Err(INVALID);
            }
        } else {
            return Err(INVALID);
        }
    }
    let content = |name: &str| {
        overrides
            .get(&name.to_uppercase())
            .or_else(|| defaults.get(&name.rsplit('.').next()?.to_uppercase()))
            .copied()
            .ok_or(INVALID)
    };
    if content(ROOT)? != REL_TYPE {
        return Err(INVALID);
    }
    let rels = text(
        files
            .get(ROOT)
            .ok_or(INVALID)?
            .expand(lane, true, stop, &mut scratch)?,
    )?;
    let main = relationships(&parse(&rels, stop)?, files, ROOT)?.ok_or(INVALID)?;
    let (kind, tag, ns) = match content(&main)? {
        DOCUMENT => (
            "docx",
            "document",
            [
                "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
                "http://purl.oclc.org/ooxml/wordprocessingml/main",
            ],
        ),
        BOOK => (
            "xlsx",
            "workbook",
            [
                "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
                "http://purl.oclc.org/ooxml/spreadsheetml/main",
            ],
        ),
        DECK if excerpt.is_some() => (
            "pptx",
            "presentation",
            [
                "http://schemas.openxmlformats.org/presentationml/2006/main",
                "http://purl.oclc.org/ooxml/presentationml/main",
            ],
        ),
        _ => return Err(INVALID),
    };
    for (name, entry) in files {
        if name == MANIFEST || name == ROOT {
            continue;
        }
        let ty = content(name)?;
        let lower = name.to_ascii_lowercase();
        let xml = name == &main
            || lower.ends_with(".xml")
            || lower.ends_with(".rels")
            || ty.ends_with("+xml")
            || matches!(ty, "application/xml" | "text/xml");
        let bytes = entry.expand(lane, xml, stop, &mut scratch)?;
        if xml {
            let xml = text(bytes)?;
            let doc = parse(&xml, stop)?;
            let root = doc.root_element();
            if ty == REL_TYPE
                || lower.ends_with(".rels")
                || root.has_tag_name((RELS, "Relationships"))
            {
                if ty != REL_TYPE {
                    return Err(INVALID);
                }
                relationships(&doc, files, name)?;
            }
            if name == &main && !ns.iter().any(|&uri| root.has_tag_name((uri, tag))) {
                return Err(INVALID);
            }
            if kind == "pptx"
                && ty == SLIDE
                && !ns.iter().any(|&uri| root.has_tag_name((uri, "sld")))
            {
                return Err(INVALID);
            }
            if let Some(out) = excerpt.as_deref_mut()
                && ((name == &main && kind != "pptx")
                    || (kind == "pptx" && ty == SLIDE && lower.starts_with("ppt/slides/"))
                    || (kind == "xlsx"
                        && (lower == "xl/sharedstrings.xml"
                            || lower.starts_with("xl/worksheets/"))))
            {
                for node in root
                    .descendants()
                    .filter(|n| n.is_element() && matches!(n.tag_name().name(), "t" | "v"))
                {
                    if out.len() >= 16384 {
                        break;
                    }
                    if let Some(value) = node.text() {
                        append(out, value);
                    }
                }
            }
        }
    }
    Ok(kind)
}

fn append(out: &mut String, value: &str) {
    if out.len() >= 16384 || value.is_empty() {
        return;
    }
    if !out.is_empty() {
        out.push(' ');
    }
    out.push_str(&value[..value.floor_char_boundary((16384 - out.len()).min(value.len()))]);
}

// Preview only. Require a text document, not merely a ZIP with content.xml.
pub(super) fn odt(
    files: &BTreeMap<String, Entry<'_>>,
    lane: &mut Lane,
    stop: &dyn Fn() -> bool,
    out: &mut String,
) -> Result<()> {
    const OFFICE: &str = "urn:oasis:names:tc:opendocument:xmlns:office:1.0";
    const TEXT: &str = "urn:oasis:names:tc:opendocument:xmlns:text:1.0";
    let mut scratch = None;
    let mime = files.get("mimetype").ok_or(INVALID)?;
    let expected = b"application/vnd.oasis.opendocument.text";
    if mime.expanded != expected.len()
        || mime.expand(lane, true, stop, &mut scratch)? != expected
        || !files.contains_key("content.xml")
    {
        return Err(INVALID);
    }
    for (name, part) in files {
        if name == "mimetype" {
            continue;
        }
        let lower = name.to_ascii_lowercase();
        if lower.starts_with("basic/") || lower.starts_with("scripts/") {
            return Err(INVALID);
        }
        let xml = lower.ends_with(".xml");
        let data = part.expand(lane, xml, stop, &mut scratch)?;
        if !xml {
            continue;
        }
        let s = text(data)?;
        let doc = parse(&s, stop)?;
        if doc
            .descendants()
            .any(|n| n.is_element() && matches!(n.tag_name().name(), "encryption-data" | "script"))
        {
            return Err(INVALID);
        }
        if name != "content.xml" {
            continue;
        }
        let root = doc.root_element();
        if !root.has_tag_name((OFFICE, "document-content")) {
            return Err(INVALID);
        }
        let body = root
            .children()
            .find(|n| n.has_tag_name((OFFICE, "body")))
            .ok_or(INVALID)?;
        let content = body
            .children()
            .find(|n| n.has_tag_name((OFFICE, "text")))
            .ok_or(INVALID)?;
        for node in content.descendants().filter(|n| n.is_text()) {
            if node
                .ancestors()
                .any(|n| n.has_tag_name((TEXT, "p")) || n.has_tag_name((TEXT, "h")))
            {
                append(out, node.text().unwrap_or_default().trim());
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn depth_limit_applies_to_each_branch_and_traversal_is_cancellable() {
        let nested = |n| format!("{}{}", "<x>".repeat(n), "</x>".repeat(n));
        assert!(parse(&nested(128), &|| false).is_ok());
        assert!(parse(&nested(129), &|| false).is_err());
        let siblings = format!("<r>{}</r>", "<x/>".repeat(2050));
        let polls = std::cell::Cell::new(0);
        let result = parse(&siblings, &|| {
            polls.set(polls.get() + 1);
            polls.get() == 2
        });
        assert!(matches!(result, Err(Error::Cancelled)));
    }
}
