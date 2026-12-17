//! exFAT 1.0, single allocation table. Never combine two TexFAT states.
use super::{Item, table::Volume};
use crate::{Error, Reader, Result, Window, volume::*};

fn checksum(bytes: &[u8], boot: bool) -> u32 {
    bytes.iter().enumerate().fold(0u32, |sum, (i, &v)| {
        if boot && matches!(i, 106 | 107 | 112) {
            sum
        } else {
            sum.rotate_right(1).wrapping_add(v as u32)
        }
    })
}

pub(super) fn boot(r: &mut Reader<'_>, area: Window, s: u32, b: &[u8; 512]) -> Result<()> {
    if b[110] != 1 || le16(b, 104) != 0x100 {
        return Err(Error::Unsupported);
    }
    let sectors = le64(b, 72);
    let fat = le32(b, 80) as u64;
    let length = le32(b, 84) as u64;
    let heap = le32(b, 88) as u64;
    let count = le32(b, 92) as u64;
    let root = le32(b, 96) as u64;
    if b[..3] != [0xeb, 0x76, 0x90]
        || b[11..64].iter().any(|&v| v != 0)
        || le16(b, 106) & !0x0e != 0
        || (b[112] > 100 && b[112] != 255)
        || b[109] > 25 - b[108]
        || fat < 24
        || fat + length > heap
        || heap >= sectors
        || count == 0
        || count > 0xfffffff5
        || count != ((sectors - heap) >> b[109]).min(0xfffffff5)
        || length * (s as u64) < (count + 2) * 4
        || !(2..count + 2).contains(&root)
    {
        return Err(Error::InvalidVolume);
    }
    let size = s as usize;
    let mut buf = vec![0; 12 * size];
    for base in [0, 12] {
        r.read(area, base * s as u64, &mut buf)?;
        let sum = checksum(&buf[..11 * size], true).to_le_bytes();
        if !buf[11 * size..]
            .as_chunks::<4>()
            .0
            .iter()
            .all(|v| *v == sum)
            || (2..=9).any(|n| buf[n * size - 4..n * size] != [0, 0, 0x55, 0xaa])
        {
            return Err(Error::BadCrc);
        }
        if buf[..106] != b[..106] || buf[108..112] != b[108..112] {
            return Err(Error::InvalidVolume);
        }
    }
    Ok(())
}

// Decode the volume's case mapping, including compressed identity runs.
fn decode(bytes: &[u8]) -> Result<Vec<u16>> {
    let mut result = Vec::with_capacity(65536);
    let mut words = bytes.as_chunks::<2>().0.iter().map(|b| le16(b, 0));
    while let Some(v) = words.next() {
        if v == 0xffff && result.len() < 65535 {
            let n = words.next().ok_or(Error::InvalidTable)? as usize;
            if n == 0 || result.len() + n > 65536 {
                return Err(Error::InvalidTable);
            }
            result.extend((result.len()..result.len() + n).map(|i| i as u16))
        } else {
            if result.len() >= 65536 {
                return Err(Error::InvalidTable);
            }
            result.push(v)
        }
    }
    if result.len() != 65536 {
        return Err(Error::InvalidTable);
    }
    Ok(result)
}

impl Volume {
    pub(super) fn system_files(
        &mut self,
        r: &mut Reader<'_>,
        root: &[u8],
        used: &mut std::collections::BTreeSet<u32>,
    ) -> Result<()> {
        let mut bitmap = None;
        let mut up = None;
        for b in root
            .as_chunks::<32>()
            .0
            .iter()
            .map(|b| b.as_slice())
            .take_while(|b| b[0] != 0)
        {
            match b[0] {
                129 if b[1] != 0 || bitmap.replace(b).is_some() => return Err(Error::InvalidTable),
                130 if up.replace(b).is_some() => return Err(Error::InvalidTable),
                _ => (),
            }
        }
        let mut read_file = |v: &mut Volume, entry: &[u8], len: u64| {
            let chain = v.chain(r, le32(entry, 20), Some(len), false, false)?;
            if chain.clusters().any(|c| !used.insert(c)) {
                return Err(Error::Overlap);
            }
            let mut data = v.read_chain(r, &chain, (64 << 20) + v.cluster)?;
            data.truncate(len as usize);
            Ok(data)
        };
        let bitmap = bitmap.ok_or(Error::InvalidTable)?;
        let len = le64(bitmap, 24);
        if len != (self.count as u64).div_ceil(8) {
            return Err(Error::InvalidTable);
        }
        if len > 64 << 20 {
            return Err(Error::Limit);
        }
        let bits = read_file(self, bitmap, len)?;
        let up = up.ok_or(Error::InvalidTable)?;
        let len = le64(up, 24);
        if len == 0 || len > 131072 || !len.is_multiple_of(2) {
            return Err(Error::InvalidTable);
        }
        let data = read_file(self, up, len)?;
        if checksum(&data, false) != le32(up, 4) {
            return Err(Error::BadCrc);
        }
        self.upcase = decode(&data)?;
        self.bitmap = bits;
        for &c in used.iter() {
            if !self.allocated(c)? {
                return Err(Error::InvalidTable);
            }
        }
        Ok(())
    }
}

// Deletion clears InUse on every member. Restore only those bits for
// verification. Do not repair corrupt sets or accept mixed membership.
pub(super) fn parse(bytes: &[u8], upcase: &[u16]) -> Result<(Item, usize)> {
    let deleted = bytes[0] == 5;
    let count = bytes[1] as usize + 1;
    if !(3..=19).contains(&count) || count * 32 > bytes.len() {
        return Err(Error::InvalidRecord);
    }
    let set = &bytes[..count * 32];
    let flag = if deleted { 0 } else { 128 };
    if set[0] != 5 | flag
        || set[32] != 64 | flag
        || set[64..]
            .as_chunks::<32>()
            .0
            .iter()
            .any(|n| n[0] != 65 | flag || n[1] != 0)
    {
        return Err(Error::InvalidRecord);
    }
    let mut sum = 0u16;
    for (i, &b) in set.iter().enumerate() {
        if !matches!(i, 2 | 3) {
            sum = sum
                .rotate_right(1)
                .wrapping_add(if i % 32 == 0 { b | 128 } else { b } as u16);
        }
    }
    if sum != le16(set, 2) {
        return Err(Error::BadCrc);
    }
    let length = set[35] as usize;
    let size = le64(set, 56);
    let first = le32(set, 52);
    let is_dir = set[4] & 16 != 0;
    if !matches!(set[33], 1 | 3)
        || length == 0
        || length.div_ceil(15) != count - 2
        || le16(set, 4) & !0x37 != 0
        || le64(set, 40) != size
        || (size == 0) != (first == 0)
        || (size == 0 && (is_dir || set[33] == 3))
    {
        return Err(Error::InvalidRecord);
    }
    let units: Vec<u16> = set[64..]
        .as_chunks::<32>()
        .0
        .iter()
        .flat_map(|e| e[2..].as_chunks::<2>().0.iter().map(|w| le16(w, 0)))
        .collect();
    if units[length..].iter().any(|&u| u != 0) {
        return Err(Error::InvalidRecord);
    }
    let mut hash = 0u16;
    for &u in &units[..length] {
        for v in upcase[u as usize].to_le_bytes() {
            hash = hash.rotate_right(1).wrapping_add(v as u16)
        }
    }
    if hash != le16(set, 36) {
        return Err(Error::BadCrc);
    }
    let name = super::unicode(&units[..length])?;
    Ok((
        Item {
            first,
            deleted,
            is_dir,
            name: Some(name),
            size,
            short: None,
            contiguous: set[33] == 3,
        },
        count * 32,
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn set() -> [u8; 96] {
        let mut entry = [0; 96];
        entry[0] = 133;
        entry[1] = 2;
        entry[4] = 32;
        entry[32] = 192;
        entry[33] = 1;
        entry[35] = 1;
        entry[36..38].copy_from_slice(&0x8020u16.to_le_bytes());
        entry[64] = 193;
        entry[66] = b'A';
        let mut sum = 0u16;
        for (i, b) in entry.iter().copied().enumerate() {
            if i != 2 && i != 3 {
                sum = sum.rotate_right(1).wrapping_add(b as u16)
            }
        }
        entry[2..4].copy_from_slice(&sum.to_le_bytes());
        entry
    }

    #[test]
    fn deleted_sets_restore_only_membership_bits() {
        let case: Vec<_> = (0..=u16::MAX).collect();
        let mut e = set();
        assert_eq!(parse(&e, &case).unwrap().0.name.as_deref(), Some("A"));
        for index in [0, 32, 64] {
            e[index] &= 127
        }
        assert!(parse(&e, &case).unwrap().0.deleted);
        for n in 32..e.len() {
            assert!(parse(&e[..n], &case).is_err());
        }
        for bit in 0..e.len() * 8 {
            let mut changed = e;
            changed[bit / 8] ^= 1 << (bit % 8);
            assert!(parse(&changed, &case).is_err(), "bit {bit}");
        }
    }

    #[test]
    fn invalid_compressed_mappings() {
        for bytes in [
            &[][..],
            &[255, 255],
            &[255, 255, 0, 0],
            &[1, 0, 2, 0, 255, 255, 255, 255],
        ] {
            assert_eq!(decode(bytes), Err(Error::InvalidTable));
        }
        let mapping = decode(&[255, 255, 255, 255, 255, 255]).unwrap();
        assert_eq!(mapping.len(), 65536);
        assert_eq!(mapping[32768], 32768);
    }
}
