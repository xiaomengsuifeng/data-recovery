//! VFAT. A deleted 8.3 entry has permanently lost its first byte.
//! LFN checksums link the long slots; never reconstruct a short name from them.
use super::{Item, unicode};
use crate::{Error, Result, volume::*};

fn legal(b: u8) -> bool {
    b == 5 || (b >= 32 && !b"\"*+,./:;<=>?[\\]|".contains(&b))
}

fn long_name(slots: &[u8], short: &[u8], deleted: bool) -> Option<String> {
    let n = slots.len() / 32;
    if !(1..=20).contains(&n) {
        return None;
    }
    let sum = slots[13];
    if !deleted
        && short
            .iter()
            .fold(0u8, |v, &b| v.rotate_right(1).wrapping_add(b))
            != sum
    {
        return None;
    }
    let mut units = Vec::with_capacity(13 * n);
    for (i, b) in slots.rchunks_exact(32).enumerate() {
        let ordinal = (i + 1) as u8 | if i + 1 == n { 64 } else { 0 };
        if b[0] != if deleted { 229 } else { ordinal }
            || b[11..14] != [15, 0, sum]
            || le16(b, 26) != 0
        {
            return None;
        }
        for j in [1, 3, 5, 7, 9, 14, 16, 18, 20, 22, 24, 28, 30] {
            units.push(le16(b, j))
        }
    }
    if let Some(i) = units.iter().position(|&u| u == 0) {
        if i < 13 * (n - 1) || units[i + 1..].iter().any(|&u| u != 65535) {
            return None;
        }
        units.truncate(i)
    }
    unicode(&units).ok()
}

fn alias(b: &[u8]) -> Option<String> {
    let mut parts = vec![];
    for (field, mask) in [(&b[..8], 8), (&b[8..11], 16)] {
        if !field.is_ascii() || field.contains(&5) {
            return None;
        }
        let mut part = std::str::from_utf8(field).ok()?.trim_end().to_string();
        if b[12] & mask != 0 {
            part.make_ascii_lowercase()
        }
        if !part.is_empty() {
            parts.push(part)
        }
    }
    if parts.is_empty() {
        None
    } else {
        Some(parts.join("."))
    }
}

// In unstructured data the deletion byte alone is not a directory signature.
// Require ASCII 8.3 padding and plausible creation and modification fields.
pub(super) fn orphan_alias(b: &[u8]) -> bool {
    let field = |chars: &[u8]| {
        let n = chars.iter().take_while(|&&c| c != 32).count();
        chars[..n].iter().all(|&c| c.is_ascii_graphic() && legal(c))
            && chars[n..].iter().all(|&c| c == 32)
    };
    let stamp = |at| {
        let time = le16(b, at);
        let date = le16(b, at + 2);
        time >> 11 < 24
            && (time >> 5) & 63 < 60
            && time & 31 < 30
            && (1..=12).contains(&((date >> 5) & 15))
            && date & 31 != 0
    };
    b[11] & 0x30 != 0
        && b[12] & !24 == 0
        && b[13] < 200
        && field(&b[1..8])
        && field(&b[8..11])
        && stamp(14)
        && stamp(22)
}

pub(super) fn parse(b: &[u8], lfns: &[u8], fat32: bool) -> Result<Item> {
    let deleted = b[0] == 229;
    let short: [u8; 11] = b[..11].try_into().unwrap();
    let is_dir = b[11] & 16 != 0;
    let size = le32(b, 28) as u64;
    if b[0] == 32
        || !short.iter().all(|&x| legal(x))
        || b[11] & 0xc8 != 0
        || (is_dir && size != 0)
        || (!fat32 && le16(b, 20) != 0)
    {
        return Err(Error::InvalidRecord);
    }
    let first = le16(b, 26) as u32 | (le16(b, 20) as u32) << 16;
    let name = long_name(lfns, &short, deleted).or_else(|| if deleted { None } else { alias(b) });
    Ok(Item {
        first,
        deleted,
        is_dir,
        name,
        size,
        short: Some(short),
        contiguous: false,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn alias_evidence() {
        let mut row = [0; 32];
        row[..11].copy_from_slice(b"FILE    TXT");
        row[12] = 24;
        assert_eq!(
            parse(&row, &[], false).unwrap().name.as_deref(),
            Some("file.txt")
        );
        row[0] = 229;
        assert!(parse(&row, &[], false).unwrap().name.is_none());
        row[2] = b'/';
        assert!(parse(&row, &[], false).is_err());
    }
    #[test]
    fn invalid_name_slots() {
        let short = b"FILE    TXT";
        let mut slot = [255; 32];
        slot[0] = 229;
        slot[11..14].copy_from_slice(&[15, 0, 34]);
        slot[26..28].fill(0);
        slot[1..5].copy_from_slice(&[b'a', 0, 0, 0]);
        assert_eq!(long_name(&slot, short, true).as_deref(), Some("a"));
        assert_eq!(long_name(&slot, short, false), None);
        slot[1..3].copy_from_slice(&0xd800u16.to_le_bytes());
        assert_eq!(long_name(&slot, short, true), None);
        slot[1..3].copy_from_slice(&[b'a', 0]);
        slot[7] = 0;
        assert_eq!(long_name(&slot, short, true), None);
    }
}
