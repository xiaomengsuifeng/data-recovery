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

fn valid_alias_tail(b: &[u8]) -> bool {
    let field = |chars: &[u8]| {
        let n = chars.iter().take_while(|&&c| c != 32).count();
        chars[..n].iter().all(|&c| c.is_ascii_graphic() && legal(c))
            && chars[n..].iter().all(|&c| c == 32)
    };
    b[12] & !24 == 0 && field(&b[1..8]) && field(&b[8..11])
}

pub(super) fn deleted_alias_hint(b: &[u8]) -> Option<String> {
    if b[0] != 0xe5 || !valid_alias_tail(b) || b[1..11] == [b' '; 10] {
        return None;
    }
    // Preserve the original 11 bytes. Only the display copy gets a placeholder.
    let mut display: [u8; 13] = b[..13].try_into().unwrap();
    display[0] = b'?';
    alias(&display)
}

// In unstructured data the deletion byte alone is not a directory signature.
// Require ASCII 8.3 padding and plausible creation and modification fields.
pub(super) fn orphan_alias(b: &[u8]) -> bool {
    let stamp = |at| {
        let time = le16(b, at);
        let date = le16(b, at + 2);
        time >> 11 < 24
            && (time >> 5) & 63 < 60
            && time & 31 < 30
            && (1..=12).contains(&((date >> 5) & 15))
            && date & 31 != 0
    };
    b[11] & 0x30 != 0 && valid_alias_tail(b) && b[13] < 200 && stamp(14) && stamp(22)
}

fn first_cluster(b: &[u8]) -> u32 {
    le16(b, 26) as u32 | (le16(b, 20) as u32) << 16
}

pub(super) fn directory_links(header: &[u8], first: u32, parent: u32) -> bool {
    let link = |b: &[u8], name: &[u8], cluster| {
        &b[..11] == name && b[11] & 0xd8 == 0x10 && first_cluster(b) == cluster && le32(b, 28) == 0
    };
    link(header, b".          ", first) && link(&header[32..], b"..         ", parent)
}

pub(super) fn parse(b: &[u8], lfns: &[u8], format: Format, orphan: bool) -> Result<Item> {
    let deleted = b[0] == 229;
    let short: [u8; 11] = b[..11].try_into().unwrap();
    let is_dir = b[11] & 16 != 0;
    let size = le32(b, 28) as u64;
    // A deleted FAT32 directory can retain its allocated size. Only a
    // reachable entry can be checked against its parent during traversal.
    let allow_residual_size = format == Format::Fat32 && deleted && !orphan;
    if b[0] == 32
        || !short.iter().all(|&x| legal(x))
        || b[11] & 0xc8 != 0
        || (is_dir && size != 0 && !allow_residual_size)
        || (format != Format::Fat32 && le16(b, 20) != 0)
    {
        return Err(Error::InvalidRecord);
    }
    let first = first_cluster(b);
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
            parse(&row, &[], Format::Fat16, false)
                .unwrap()
                .name
                .as_deref(),
            Some("file.txt")
        );
        row[0] = 229;
        assert!(
            parse(&row, &[], Format::Fat16, false)
                .unwrap()
                .name
                .is_none()
        );
        row[2] = b'/';
        assert!(parse(&row, &[], Format::Fat16, false).is_err());
    }
    #[test]
    fn residual_size_requires_a_reachable_deleted_fat32_directory() {
        let mut row = [0; 32];
        row[..11].copy_from_slice(b"\xe5ELETE~1   ");
        row[11] = 16;
        row[26] = 7;
        row[28..].copy_from_slice(&32768u32.to_le_bytes());
        for format in [Format::Fat12, Format::Fat16, Format::Fat32] {
            assert!(parse(&row, &[], format, true).is_err());
            assert_eq!(
                parse(&row, &[], format, false).is_ok(),
                format == Format::Fat32
            );
        }
        row[0] = b'D';
        assert!(parse(&row, &[], Format::Fat32, false).is_err());
        row[28..].fill(0);
        assert!(parse(&row, &[], Format::Fat32, false).is_ok());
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
