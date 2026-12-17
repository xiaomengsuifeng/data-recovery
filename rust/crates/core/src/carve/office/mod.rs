//! A ZIP end record fixes a single possible start. Intersect that start with
//! the local-header index instead of rereading 64 MiB for every PK marker.
mod xml;
use super::*;
use crate::volume::{le16, le32};
use flate2::{Decompress, FlushDecompress, Status};
use std::{
    collections::{BTreeMap, BTreeSet},
    ops::Range,
};

const INVALID: Error = Error::InvalidRecord;
const MAX: u64 = 64 << 20;

pub(super) fn probe(
    r: &mut Reader<'_>,
    lane: &mut Lane,
    starts: &[u64],
    at: u64,
    run: &Range<u64>,
) -> Result<Option<Found>> {
    if run.end - at < 22 {
        return Ok(None);
    }
    let mut end = [0; 22];
    lane.read(r, at, &mut end, false)?;
    let count = le16(&end, 10) as usize;
    let cd = le32(&end, 16) as u64;
    let bytes = le32(&end, 12) as u64;
    let length = cd + bytes + 22 + le16(&end, 20) as u64;
    let Some(start) = at.checked_sub(cd + bytes) else {
        return Ok(None);
    };
    if &end[..4] != b"PK\x05\x06"
        || le32(&end, 4) != 0
        || le16(&end, 8) as usize != count
        || !(1..=4096).contains(&count)
        || cd < 30
        || bytes < 46 * count as u64
        || length > MAX
        || start < run.start
        || length > run.end - start
        || starts.binary_search(&start).is_err()
    {
        return Ok(None);
    }
    // Check the central directory before allocating space for a large body.
    // Every accepted package has this exact ASCII member name. A hit is only
    // a necessary condition; local headers, CRCs and XML are still checked.
    let mut directory = Vec::new();
    if bytes <= 1 << 20 {
        directory.resize(bytes as usize, 0);
        for (i, b) in directory.chunks_mut(65536).enumerate() {
            lane.read(r, start + cd + (i as u64) * 65536, b, false)?;
        }
        if memchr::memmem::find(&directory, xml::MANIFEST.as_bytes()).is_none() {
            return Ok(None);
        }
    }
    if lane.remaining < length - directory.len() as u64 {
        return Err(Error::Limit);
    }
    let mut buf = vec![0; length as usize];
    let mut hash = Sha256::new();
    let split = if directory.is_empty() { 0 } else { cd as usize };
    let (body, rest) = buf.split_at_mut(split);
    let (central, footer) = rest.split_at_mut(directory.len());
    central.copy_from_slice(&directory);
    drop(directory);
    let mut offset = start;
    for (data, cached) in [(body, false), (central, true), (footer, false)] {
        for b in data.chunks_mut(65536) {
            if !cached {
                lane.read(r, offset, b, false)?;
            }
            hash.update(&*b);
            offset += b.len() as u64;
        }
    }
    let parts = entries(&buf, cd as usize, (at - start) as usize, count, r.cancelled)?;
    let kind = match xml::package(&parts, lane, r.cancelled, None)? {
        "docx" => Kind::Docx,
        "xlsx" => Kind::Xlsx,
        _ => return Err(INVALID),
    };
    Ok(Some(Found {
        kind,
        size: length,
        sha256: hex(&hash.finalize()),
        extents: vec![[start, length]],
        validation: "opc_xml_crc",
        dimensions: None,
    }))
}

/// Validate the entire archive, including relationships and CRCs, before
/// releasing text. No ZIP member is written to disk or opened by name.
pub fn excerpt(data: &[u8], stop: &dyn Fn() -> bool) -> Result<(&'static str, String)> {
    if data.len() > 32 << 20 || data.len() < 22 {
        return Err(INVALID);
    }
    let pos = (data.len().saturating_sub(65557)..=data.len() - 22)
        .rev()
        .find(|&p| {
            data[p..].starts_with(b"PK\x05\x06")
                && p + 22 + le16(data, p + 20) as usize == data.len()
        })
        .ok_or(INVALID)?;
    let end = &data[pos..];
    let cd = le32(end, 16) as usize;
    let n = le16(end, 10) as usize;
    if le32(end, 4) != 0
        || n != le16(end, 8) as usize
        || !(1..=4096).contains(&n)
        || cd.checked_add(le32(end, 12) as usize) != Some(pos)
    {
        return Err(INVALID);
    }
    let parts = entries(data, cd, pos, n, stop)?;
    let mut lane = Lane {
        remaining: 64 << 20,
        ..Default::default()
    };
    let mut text = String::new();
    let kind = if parts.contains_key("mimetype") && !parts.contains_key("[Content_Types].xml") {
        xml::odt(&parts, &mut lane, stop, &mut text)?;
        "odt"
    } else {
        xml::package(&parts, &mut lane, stop, Some(&mut text))?
    };
    Ok((kind, text))
}

struct Entry<'a> {
    data: &'a [u8],
    deflated: bool,
    crc: u32,
    expanded: usize,
}

fn safe(name: &str) -> bool {
    !name.is_empty()
        && !name.contains(['\\', ':', '%', '?', '#'])
        && !name.chars().any(char::is_control)
        && !name
            .split('/')
            .any(|s| s.is_empty() || s.ends_with(['.', ' ']))
}

fn extra(mut bytes: &[u8]) -> Result<()> {
    let mut seen = BTreeSet::new();
    while !bytes.is_empty() {
        if bytes.len() < 4 {
            return Err(INVALID);
        }
        let k = le16(bytes, 0);
        if matches!(k, 1 | 0x17 | 0x7075 | 0x9901) || !seen.insert(k) {
            return Err(INVALID);
        }
        bytes = bytes.get(4 + le16(bytes, 2) as usize..).ok_or(INVALID)?;
    }
    Ok(())
}

fn name(raw: &[u8], flags: u16) -> Result<String> {
    if flags & 0x800 != 0 || raw.is_ascii() {
        return std::str::from_utf8(raw)
            .map(str::to_string)
            .map_err(|_| INVALID);
    }
    const HIGH: [char; 128] = [
        'Ç', 'ü', 'é', 'â', 'ä', 'à', 'å', 'ç', 'ê', 'ë', 'è', 'ï', 'î', 'ì', 'Ä', 'Å', 'É', 'æ',
        'Æ', 'ô', 'ö', 'ò', 'û', 'ù', 'ÿ', 'Ö', 'Ü', '¢', '£', '¥', '₧', 'ƒ', 'á', 'í', 'ó', 'ú',
        'ñ', 'Ñ', 'ª', 'º', '¿', '⌐', '¬', '½', '¼', '¡', '«', '»', '░', '▒', '▓', '│', '┤', '╡',
        '╢', '╖', '╕', '╣', '║', '╗', '╝', '╜', '╛', '┐', '└', '┴', '┬', '├', '─', '┼', '╞', '╟',
        '╚', '╔', '╩', '╦', '╠', '═', '╬', '╧', '╨', '╤', '╥', '╙', '╘', '╒', '╓', '╫', '╪', '┘',
        '┌', '█', '▄', '▌', '▐', '▀', 'α', 'ß', 'Γ', 'π', 'Σ', 'σ', 'µ', 'τ', 'Φ', 'Θ', 'Ω', 'δ',
        '∞', 'φ', 'ε', '∩', '≡', '±', '≥', '≤', '⌠', '⌡', '÷', '≈', '°', '∙', '·', '√', 'ⁿ', '²',
        '■', '\u{a0}',
    ];
    Ok(raw
        .iter()
        .map(|&b| {
            if b < 128 {
                b as char
            } else {
                HIGH[(b - 128) as usize]
            }
        })
        .collect())
}

fn entries<'a>(
    data: &'a [u8],
    cd: usize,
    eocd: usize,
    count: usize,
    stop: &dyn Fn() -> bool,
) -> Result<BTreeMap<String, Entry<'a>>> {
    let mut files = BTreeMap::new();
    let mut names = BTreeSet::new();
    let mut spans = Vec::with_capacity(count);
    let mut total = 0usize;
    let mut pos = cd;
    for _ in 0..count {
        if stop() {
            return Err(Error::Cancelled);
        }
        let h = data
            .get(pos..eocd)
            .filter(|h| h.len() >= 46 && h.starts_with(b"PK\x01\x02"))
            .ok_or(INVALID)?;
        let (flags, method) = (le16(h, 8), le16(h, 10));
        let (compressed, expanded, local) = (
            le32(h, 20) as usize,
            le32(h, 24) as usize,
            le32(h, 42) as usize,
        );
        let (n, x) = (le16(h, 28) as usize, le16(h, 30) as usize);
        let next = 46 + n + x + le16(h, 32) as usize;
        total = total.checked_add(expanded).ok_or(INVALID)?;
        if next > h.len()
            || n == 0
            || !(10..=20).contains(&le16(h, 6))
            || !matches!(method, 0 | 8)
            || flags & !0x080e != 0
            || (method == 0 && (flags & 6 != 0 || compressed != expanded))
            || le16(h, 34) != 0
            || local.checked_add(30).is_none_or(|end| end > cd)
            || total > 256 << 20
            || (expanded > 1 << 20 && expanded as u64 > 200 * compressed as u64)
        {
            return Err(INVALID);
        }
        let raw = &h[46..46 + n];
        let name = name(raw, flags)?;
        let part = name.strip_suffix('/').unwrap_or(&name);
        let mode = le16(h, 40) & 0xf000;
        if !safe(part)
            || !names.insert(part.to_uppercase())
            || part
                .rsplit('/')
                .next()
                .unwrap()
                .eq_ignore_ascii_case("vbaproject.bin")
            || (h[5] == 3 && !matches!(mode, 0 | 0x4000 | 0x8000))
            || ((h[38] & 16 != 0 || mode == 0x4000) && !name.ends_with('/'))
            || (name.ends_with('/') && (expanded != 0 || compressed != 0 || le32(h, 16) != 0))
        {
            return Err(INVALID);
        }
        extra(&h[46 + n..46 + n + x])?;
        let l = &data[local..cd];
        let start = 30 + n + le16(l, 28) as usize;
        let end = start.checked_add(compressed).ok_or(INVALID)?;
        if end > l.len()
            || !l.starts_with(b"PK\x03\x04")
            || l[4..14] != h[6..16]
            || le16(l, 26) as usize != n
            || &l[30..30 + n] != raw
        {
            return Err(INVALID);
        }
        extra(&l[30 + n..start])?;
        let meta = &h[16..28];
        if &l[14..26] != meta && (flags & 8 == 0 || l[14..26] != [0; 12]) {
            return Err(INVALID);
        }
        let descriptor = if flags & 8 == 0 {
            0
        } else if l[end..]
            .strip_prefix(b"PK\x07\x08")
            .is_some_and(|s| s.starts_with(meta))
        {
            16
        } else if l[end..].starts_with(meta) {
            12
        } else {
            return Err(INVALID);
        };
        spans.push((local, local + end + descriptor));
        if !name.ends_with('/') {
            files.insert(
                name,
                Entry {
                    data: &l[start..end],
                    deflated: method == 8,
                    crc: le32(h, 16),
                    expanded,
                },
            );
        }
        pos += next;
    }
    spans.sort_unstable();
    let mut expected = 0;
    for (start, end) in spans {
        if start != expected {
            return Err(INVALID);
        }
        expected = end;
    }
    if expected != cd || pos != eocd {
        return Err(INVALID);
    }
    Ok(files)
}

type Inflater = Option<(Decompress, Vec<u8>)>;

impl Entry<'_> {
    fn expand(
        &self,
        lane: &mut Lane,
        xml: bool,
        stop: &dyn Fn() -> bool,
        scratch: &mut Inflater,
    ) -> Result<Vec<u8>> {
        if xml && self.expanded > 8 << 20 {
            return Err(INVALID);
        }
        let mut output = Vec::new();
        let mut crc = crc32fast::Hasher::new();
        let mut size = 0;
        let mut accept = |bytes: &[u8]| -> Result<()> {
            if stop() {
                return Err(Error::Cancelled);
            }
            lane.charge(bytes.len() as u64)?;
            lane.expanded_bytes += bytes.len() as u64;
            size += bytes.len();
            if size > self.expanded {
                return Err(INVALID);
            }
            crc.update(bytes);
            if xml {
                output.extend_from_slice(bytes);
            }
            Ok(())
        };
        if self.deflated {
            let (dec, buf) =
                scratch.get_or_insert_with(|| (Decompress::new(false), vec![0; 65536]));
            dec.reset(false);
            loop {
                let (a, b) = (dec.total_in() as usize, dec.total_out());
                let input = &self.data[a..self.data.len().min(a + 65536)];
                let state = dec
                    .decompress(input, buf, FlushDecompress::None)
                    .map_err(|_| INVALID)?;
                accept(&buf[..(dec.total_out() - b) as usize])?;
                if state == Status::StreamEnd {
                    break;
                }
                if dec.total_in() as usize == a && dec.total_out() == b {
                    return Err(INVALID);
                }
            }
            if dec.total_in() as usize != self.data.len() {
                return Err(INVALID);
            }
        } else {
            for block in self.data.chunks(65536) {
                accept(block)?;
            }
        }
        if size != self.expanded || crc.finalize() != self.crc {
            return Err(Error::BadCrc);
        }
        Ok(output)
    }
}
