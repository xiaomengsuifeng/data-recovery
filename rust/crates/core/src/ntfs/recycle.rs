//! Scope associations to a single scan, volume, SID and exact suffix.
use super::*;

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Metadata {
    pub version: u64,
    pub original_path: String,
    pub original_size: u64,
    pub deleted_at: String,
    pub metadata_record: u64,
}

fn key(s: &str) -> Option<(String, bool)> {
    let s = s.strip_prefix('/')?.to_ascii_lowercase();
    let mut parts = s.split('/');
    if parts.next()? != "$recycle.bin" {
        return None;
    }
    let sid = parts.next()?.strip_prefix("s-1-")?;
    let mut count = 0;
    for n in sid.split('-') {
        if n.is_empty()
            || (n.starts_with('0') && n.len() != 1)
            || !n.bytes().all(|b| b.is_ascii_digit())
            || n.parse::<u64>().ok()? > if count == 0 { MASK } else { u32::MAX as u64 }
        {
            return None;
        }
        count += 1;
    }
    let name = parts.next()?;
    if !(2..=16).contains(&count)
        || parts.next().is_some()
        || name.ends_with(['.', ' '])
        || name.contains([':', '\\', '*', '?', '"', '<', '>', '|'])
        || name.chars().any(char::is_control)
    {
        return None;
    }
    let meta = name.starts_with("$i");
    if !meta && !name.starts_with("$r") {
        return None;
    }
    let tail = &name[2..];
    if !(tail.len() == 6 || (tail.len() > 7 && tail.as_bytes()[6] == b'.'))
        || !tail.bytes().take(6).all(|b| b.is_ascii_alphanumeric())
    {
        return None;
    }
    Some((format!("{sid}/{tail}"), meta))
}

// FILETIME is UTC in 100-ns ticks. Keep all seven fractional digits.
fn utc(value: u64) -> Option<String> {
    let secs = value / 10_000_000;
    let mut days = secs / 86400;
    let mut year = 1601 + days / 146097 * 400;
    days %= 146097;
    while year <= 9999 {
        let leap =
            year.is_multiple_of(4) && (!year.is_multiple_of(100) || year.is_multiple_of(400));
        let n = 365 + u64::from(leap);
        if days < n {
            for (m, d) in [
                31,
                28 + u64::from(leap),
                31,
                30,
                31,
                30,
                31,
                31,
                30,
                31,
                30,
                31,
            ]
            .iter()
            .enumerate()
            {
                if days < *d {
                    return Some(format!(
                        "{year:04}-{:02}-{:02}T{:02}:{:02}:{:02}.{:07}Z",
                        m + 1,
                        days + 1,
                        secs / 3600 % 24,
                        secs / 60 % 60,
                        secs % 60,
                        value % 10_000_000
                    ));
                }
                days -= d;
            }
            return None;
        }
        year += 1;
        days -= n;
    }
    None
}

fn parse(b: &[u8], metadata_record: u64) -> Option<Metadata> {
    if b.len() < 28 {
        return None;
    }
    let version = le64(b, 0);
    let raw = match version {
        1 if b.len() == 544 => &b[24..],
        2 if (2..=32768).contains(&le32(b, 24)) && b.len() == 28 + 2 * le32(b, 24) as usize => {
            &b[28..]
        }
        _ => return None,
    };
    let path = text(raw).ok()?;
    let (s, pad) = path.split_once('\0')?;
    if (version == 2 && !pad.is_empty())
        || pad.chars().any(|c| c != '\0')
        || s.chars().any(char::is_control)
        || s.contains(['*', '?', '"', '<', '>', '|'])
    {
        return None;
    }
    let normalized = s.replace('\\', "/");
    let tail = if let Some(unc) = normalized.strip_prefix("//") {
        if unc.split('/').count() < 3 {
            return None;
        }
        unc
    } else if normalized.as_bytes().first()?.is_ascii_alphabetic()
        && normalized[1..].starts_with(":/")
    {
        &normalized[3..]
    } else {
        return None;
    };
    if tail
        .split('/')
        .any(|n| matches!(n, "" | "." | "..") || n.contains(':'))
    {
        return None;
    }
    Some(Metadata {
        version,
        metadata_record,
        original_path: s.into(),
        original_size: le64(b, 8),
        deleted_at: utc(le64(b, 16))?,
    })
}

pub(super) fn associate(r: &mut Reader<'_>, cat: &mut Catalog) -> Result<()> {
    let mut pairs = BTreeMap::<String, [Vec<usize>; 2]>::new();
    for (i, f) in cat.files.iter_mut().enumerate() {
        let Some(s) = &f.observed else { continue };
        if !s
            .get(..14)
            .is_some_and(|x| x.eq_ignore_ascii_case("/$Recycle.Bin/"))
        {
            continue;
        }
        f.path = None;
        f.evidence = "recycle_name_only";
        if let Some((k, meta)) = key(s) {
            pairs.entry(k).or_default()[usize::from(meta)].push(i);
            if meta {
                f.method = "recycle_metadata"
            }
        }
    }
    for [files, indices] in pairs.values() {
        r.checkpoint()?;
        let ([file], [info]) = (files.as_slice(), indices.as_slice()) else {
            continue;
        };
        let idx = &cat.files[*info];
        if !(28..=65564).contains(&idx.size) || idx.fragment() {
            continue;
        }
        let mut bytes = Vec::with_capacity(idx.size as usize);
        idx.copy(r, cat.volume.area, |b| {
            bytes.extend_from_slice(b);
            Ok(())
        })?;
        let Some(meta) = parse(&bytes, idx.record.ok_or(Error::InvalidRecord)?) else {
            continue;
        };
        let f = &mut cat.files[*file];
        if f.fragment() || meta.original_size != f.size {
            continue;
        }
        let s = meta.original_path.replace('\\', "/");
        f.path = Some(if s.starts_with("//") {
            s[1..].to_string()
        } else {
            s[2..].to_string()
        });
        f.evidence = "recycle_metadata_association_unverified";
        f.recycle = Some(meta);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn metadata(version: u64, name: &str) -> Vec<u8> {
        let mut b = Vec::new();
        for v in [version, u64::MAX, 116_444_736_001_234_567] {
            b.extend(v.to_le_bytes())
        }
        if version == 2 {
            b.extend(((name.encode_utf16().count() + 1) as u32).to_le_bytes())
        }
        for c in name.encode_utf16().chain([0]) {
            b.extend(c.to_le_bytes())
        }
        if version == 1 {
            b.resize(544, 0)
        }
        b
    }

    #[test]
    fn recycle_claim_requires_exact_encoding_termination_and_absolute_item() {
        for v in [1, 2] {
            let name = r"Z:\中文\🗂.docx";
            let mut b = metadata(v, name);
            let m = parse(&b, 23).unwrap();
            assert_eq!(m.original_path, name);
            assert_eq!(m.original_size, u64::MAX);
            assert_eq!(m.deleted_at, "1970-01-01T00:00:00.1234567Z");
            for n in 0..b.len() {
                assert!(parse(&b[..n], 23).is_none())
            }
            *b.last_mut().unwrap() = 1;
            assert!(parse(&b, 23).is_none());
            for invalid in [
                r"..\x",
                r"C:relative",
                r"Z:\dir\..\x",
                r"\\host\share",
                r"\\?\C:\x",
                r"C:\x:ads",
                r"D:\a\\b",
                "C:\\a\0b",
            ] {
                assert!(parse(&metadata(v, invalid), 23).is_none(), "{invalid}");
            }
            assert!(parse(&metadata(v, r"\\host\share\x"), 23).is_some())
        }
        assert!(parse(&metadata(3, r"Z:\x"), 1).is_none());
        let mut b = metadata(2, r"Z:\x");
        b[34..36].copy_from_slice(&0xd800u16.to_le_bytes());
        assert!(parse(&b, 1).is_none());
        let path = format!("Z:\\{}", "x".repeat(32764));
        assert!(parse(&metadata(2, &path), 1).is_some());
        assert!(parse(&metadata(2, &(path + "x")), 1).is_none());
    }

    #[test]
    fn calendar_limits_and_centuries() {
        assert_eq!(utc(0).unwrap(), "1601-01-01T00:00:00.0000000Z");
        assert_eq!(
            utc(125_962_560_000_000_000).unwrap(),
            "2000-02-29T00:00:00.0000000Z"
        );
        let end = 2_650_467_744_000_000_000;
        assert_eq!(utc(end - 1).unwrap(), "9999-12-31T23:59:59.9999999Z");
        assert_eq!(utc(end), None);
        assert_eq!(utc(u64::MAX), None);
    }

    #[test]
    fn pair_keys_are_local_exact_and_sid_bounded() {
        let (i, meta) = key("/$Recycle.Bin/S-1-5-21-2/$IABC123.中文").unwrap();
        let (r, payload) = key("/$recycle.bin/s-1-5-21-2/$rabc123.中文").unwrap();
        assert!(meta && !payload && i == r);
        for suffix in [
            "S-1-5-21-3/$RABC123.中文",
            "S-1-5-21-2/$RABC123.a",
            "S-1-5-21-2/$RABC124.中文",
        ] {
            assert_ne!(key(&format!("/$Recycle.Bin/{suffix}")).unwrap().0, i)
        }
        for suffix in [
            "S-1-5/$Iabc123",
            "S-1-5-00/$Iabc123",
            "S-1-5-4294967296/$Iabc123",
            "S-1-281474976710656-1/$Iabc123",
            "S-1-5-1/$Iabc123.",
            "S-1-5-1/$Rabc123/x",
            "S-1-5-1/$Rabc12",
            "S-1-5-1/$Rabc!23.x",
            "S-1-5-1/$Rabc123.x:ads",
        ] {
            assert!(key(&format!("/$Recycle.Bin/{suffix}")).is_none())
        }
        let suffix = |s: &str| {
            key(&format!("/$Recycle.Bin/S-1-5-1/$Rabc123.{s}"))
                .unwrap()
                .0
        };
        assert_ne!(suffix("ß"), suffix("SS"));
    }
}
