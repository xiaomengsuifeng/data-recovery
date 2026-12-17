//! Cross-extent checks for metadata that the JPEG entropy decoder skips.
//! Consistent offsets can rule out a join, never prove the original bytes.
use super::{Parsed, Reject, check, entropy::Decoder, markers};

fn icc(data: &[u8]) -> Parsed<()> {
    let (&seq, rest) = data.split_first().ok_or(Reject::Marker)?;
    let (&count, profile) = rest.split_first().ok_or(Reject::Marker)?;
    if seq == 0 || seq > count {
        return Err(Reject::Marker);
    }
    // Offsets are relative to the reassembled profile, not one fragment.
    if count != 1 {
        return Ok(());
    }
    let word = |i| u32::from_be_bytes(profile[i..i + 4].try_into().unwrap()) as usize;
    if profile.len() < 132 || word(0) != profile.len() || &profile[36..40] != b"acsp" {
        return Err(Reject::Marker);
    }
    let entries = word(128);
    if entries == 0 || entries > (profile.len() - 132) / 12 {
        return Err(Reject::Marker);
    }
    let end = 132 + 12 * entries;
    for i in (132..end).step_by(12) {
        let (offset, length) = (word(i + 4), word(i + 8));
        if offset < end
            || !offset.is_multiple_of(4)
            || length < 8
            || offset.checked_add(length).is_none_or(|n| n > profile.len())
        {
            return Err(Reject::Marker);
        }
    }
    Ok(())
}

fn exif(tiff: &[u8], stop: &dyn Fn() -> bool) -> Parsed<()> {
    let little = match tiff.get(..4) {
        Some(b"II*\0") => true,
        Some(b"MM\0*") => false,
        _ => return Err(Reject::Marker),
    };
    let number = |at: usize, len: usize| -> Parsed<usize> {
        let buf = tiff
            .get(at..at.checked_add(len).ok_or(Reject::Marker)?)
            .ok_or(Reject::Marker)?;
        let mut v = 0;
        for i in 0..len {
            v = (v << 8) | usize::from(buf[if little { len - i - 1 } else { i }]);
        }
        Ok(v)
    };
    let mut pending = vec![number(4, 4)?];
    let mut visited = Vec::new();
    let mut entries = 0;
    while let Some(at) = pending.pop() {
        check(stop)?;
        if at < 8 || visited.len() >= 32 || visited.contains(&at) {
            return Err(Reject::Marker);
        }
        visited.push(at);
        let count = number(at, 2)?;
        entries += count;
        if entries > 5461 {
            return Err(Reject::Marker);
        }
        let end = at + 2 + 12 * count;
        let next = number(end, 4)?;
        if next != 0 {
            pending.push(next);
        }
        let (mut offset, mut length) = (None, None);
        for i in (at + 2..end).step_by(12) {
            let (tag, kind, n) = (number(i, 2)?, number(i + 2, 2)?, number(i + 4, 4)?);
            let unit = match kind {
                1 | 2 | 6 | 7 => 1,
                3 | 8 => 2,
                4 | 9 | 11 | 13 => 4,
                5 | 10 | 12 => 8,
                _ => return Err(Reject::Marker),
            };
            let size = n.checked_mul(unit).ok_or(Reject::Marker)?;
            let value = number(i + 8, 4)?;
            if size > 4 && (value < 8 || value.checked_add(size).is_none_or(|e| e > tiff.len())) {
                return Err(Reject::Marker);
            }
            if matches!(tag, 0x8769 | 0x8825 | 0xa005 | 0x201 | 0x202) {
                if !matches!(kind, 4 | 13) || n != 1 {
                    return Err(Reject::Marker);
                }
                match tag {
                    0x201 => offset = Some(value),
                    0x202 => length = Some(value),
                    _ => pending.push(value),
                }
            }
        }
        if offset.is_some() || length.is_some() {
            let (at, len) = offset.zip(length).ok_or(Reject::Marker)?;
            let thumb = tiff
                .get(at..at.checked_add(len).ok_or(Reject::Marker)?)
                .ok_or(Reject::Marker)?;
            // Nested JPEG parsing does not recursively enter EXIF.
            let mut decoder = Decoder::new(1);
            let used = markers::parse(thumb, false, &mut decoder, stop)?.size;
            // Allow at most three trailing zero bytes inside the declared length.
            let padding = &thumb[used..];
            if padding.len() > 3 || padding.iter().any(|&b| b != 0) {
                return Err(Reject::Marker);
            }
        }
    }
    Ok(())
}

fn payload(tag: u8, data: &[u8], stop: &dyn Fn() -> bool) -> Parsed<()> {
    if tag == 0xe1 {
        if let Some(tiff) = data.strip_prefix(b"Exif\0\0") {
            return exif(tiff, stop);
        }
        if let Some(xml) = data.strip_prefix(b"http://ns.adobe.com/xap/1.0/\0") {
            let text = std::str::from_utf8(xml).map_err(|_| Reject::Marker)?;
            let unpadded = text.trim_end_matches('\0');
            if text.len() - unpadded.len() > 3 {
                return Err(Reject::Marker);
            }
            let opts = roxmltree::ParsingOptions {
                allow_dtd: false,
                nodes_limit: 16384,
                ..Default::default()
            };
            roxmltree::Document::parse_with_options(unpadded, opts).map_err(|_| Reject::Marker)?;
        }
    } else if tag == 0xe2
        && let Some(profile) = data.strip_prefix(b"ICC_PROFILE\0")
    {
        return icc(profile);
    }
    Ok(())
}

/// Called only on a fully validated stream. Check APP/COM boundaries
/// including splits in a length word and segments between progressive scans.
pub(crate) fn validate(data: &[u8], extents: &[[u64; 2]], stop: &dyn Fn() -> bool) -> Parsed<bool> {
    let mut at = 2;
    let mut crossed = false;
    let mut boundary = 0;
    for &[_start, n] in extents.iter().take(extents.len().saturating_sub(1)) {
        boundary += n as usize;
        while at < boundary {
            check(stop)?;
            let start = at;
            while data.get(at) == Some(&255) {
                at += 1;
                if at.is_multiple_of(super::CHECK_BYTES) {
                    check(stop)?;
                }
            }
            let tag = *data.get(at).ok_or(Reject::Marker)?;
            if tag == 217 {
                return Ok(crossed);
            }
            at += 1;
            let size = u16::from_be_bytes(
                data.get(at..at + 2)
                    .ok_or(Reject::Marker)?
                    .try_into()
                    .unwrap(),
            ) as usize;
            let body = data.get(at + 2..at + size).ok_or(Reject::Marker)?;
            at += size;
            if matches!(tag, 0xe0..=0xef | 0xfe) && start < boundary && boundary < at {
                payload(tag, body, stop)?;
                crossed = true;
            }
            if tag == 0xda {
                at = markers::entropy_end(data, at, stop, None, &mut 0)?;
            }
        }
    }
    Ok(crossed)
}
