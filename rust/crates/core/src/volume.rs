use super::{Error, Reader, Result, Window};
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Format {
    Ntfs,
    Exfat,
    Fat12,
    Fat16,
    Fat32,
}

pub(crate) fn le16(b: &[u8], p: usize) -> u16 {
    u16::from_le_bytes([b[p], b[p + 1]])
}
pub(crate) fn le32(b: &[u8], p: usize) -> u32 {
    u32::from_le_bytes([b[p], b[p + 1], b[p + 2], b[p + 3]])
}
pub(crate) fn le64(b: &[u8], p: usize) -> u64 {
    u64::from(le32(b, p)) | (u64::from(le32(b, p + 4)) << 32)
}

pub(crate) fn boot_signature(b: &[u8; 512]) -> bool {
    b[510..] == [0x55, 0xaa]
}

pub(crate) fn looks_like_volume(b: &[u8; 512]) -> bool {
    matches!(&b[3..11], b"NTFS    " | b"EXFAT   ")
        || (matches!(b[0], 0xeb | 0xe9)
            && le16(b, 11) != 0
            && b[13].is_power_of_two()
            && matches!(b[16], 1 | 2))
}

// Check the declared extent before reading any allocation or catalog data.
fn geometry(b: &[u8; 512], sector: u32) -> Result<(Format, u64)> {
    if !boot_signature(b) {
        return Err(Error::InvalidVolume);
    }
    if &b[3..11] == b"EXFAT   " {
        if !(9..=12).contains(&b[108]) || 1u32 << b[108] != sector {
            return Err(Error::SectorSize);
        }
        return Ok((Format::Exfat, le64(b, 72)));
    }
    if u32::from(le16(b, 11)) != sector {
        return Err(Error::SectorSize);
    }
    if &b[3..11] == b"NTFS    " {
        return Ok((Format::Ntfs, le64(b, 40)));
    }
    if !looks_like_volume(b) {
        return Err(Error::Unsupported);
    }
    let reserved = u64::from(le16(b, 14));
    let roots = u64::from(le16(b, 17));
    let small = le16(b, 19);
    let total = if small != 0 {
        u64::from(small)
    } else {
        u64::from(le32(b, 32))
    };
    let legacy = roots != 0;
    let fat = if legacy {
        u64::from(le16(b, 22))
    } else {
        u64::from(le32(b, 36))
    };
    if reserved == 0 || fat == 0 || (!legacy && (small != 0 || le16(b, 22) != 0)) {
        return Err(Error::InvalidVolume);
    }
    let bps = u64::from(sector);
    let overhead = reserved + u64::from(b[16]) * fat + (roots * 32).div_ceil(bps);
    let clusters = total.checked_sub(overhead).ok_or(Error::InvalidVolume)? / u64::from(b[13]);
    let (kind, bits) = match (clusters, legacy) {
        (1..=4084, true) => (Format::Fat12, 12),
        (4085..=65524, true) => (Format::Fat16, 16),
        (65525..=0x0fffffee, false) if (2..clusters + 2).contains(&u64::from(le32(b, 44))) => {
            (Format::Fat32, 32)
        }
        _ => return Err(Error::InvalidVolume),
    };
    if (clusters + 2) * bits > fat * bps * 8 {
        return Err(Error::InvalidVolume);
    }
    Ok((kind, total))
}

pub(crate) fn selected_boot(
    reader: &mut Reader<'_>,
    area: Window,
    sector: u32,
) -> Result<([u8; 512], u16, Format, u64)> {
    let mut boot = [0; 512];
    reader.read(area, 0, &mut boot)?;
    let original = match geometry(&boot, sector) {
        Ok((kind, count)) => {
            if count == 0 {
                return Err(Error::InvalidVolume);
            }
            // Never reinterpret a valid BPB with an out-of-bounds length.
            area.sectors(0, count, sector)?;
            return Ok((boot, 0, kind, count));
        }
        Err(e) => e,
    };
    if matches!(&boot[3..11], b"NTFS    " | b"EXFAT   ")
        || le16(&boot, 17) != 0
        || le16(&boot, 22) != 0
        || (boot_signature(&boot) && original == Error::SectorSize)
    {
        return Err(original);
    }
    let pointer = le16(&boot, 50);
    let reserved = le16(&boot, 14);
    let mut backup = None;
    for pos in [6, pointer]
        .into_iter()
        .take(if pointer != 6 && pointer > 0 && pointer < reserved {
            2
        } else {
            1
        })
    {
        if area.sectors(pos.into(), 1, sector).is_err() {
            continue;
        }
        reader.read(area, u64::from(pos) * u64::from(sector), &mut boot)?;
        let Ok((Format::Fat32, count)) = geometry(&boot, sector) else {
            continue;
        };
        if le16(&boot, 50) != pos
            || le16(&boot, 14) <= pos
            || area.sectors(0, count, sector).is_err()
            || !fat32_fields(&boot)
        {
            continue;
        }
        if backup.replace((boot, pos, Format::Fat32, count)).is_some() {
            return Err(Error::InvalidVolume);
        }
    }
    backup.ok_or(original)
}

pub(crate) fn fat32_fields(b: &[u8; 512]) -> bool {
    let flags = le16(b, 40);
    (b[0] == 0xe9 || (b[0] == 0xeb && b[2] == 0x90))
        && matches!(b[21], 0xf0 | 0xf8..=0xff)
        && le16(b, 42) == 0
        && flags & !0x8f == 0
        && (flags & 128 == 0 || (flags & 15) < b[16] as u16)
        && [le16(b, 48), le16(b, 50)]
            .iter()
            .all(|&v| v == 0xffff || v < le16(b, 14))
}

pub(crate) fn probe(
    reader: &mut Reader<'_>,
    area: Window,
    sector: u32,
) -> Result<(Format, u64, bool)> {
    let (_, pos, kind, count) = selected_boot(reader, area, sector)?;
    Ok((kind, count, pos != 0))
}
