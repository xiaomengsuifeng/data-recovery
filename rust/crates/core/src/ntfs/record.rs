//! FILE records and mapping pairs. All pointers here are offsets in a bounded
//! slice. Only the caller can convert a validated cluster run to image bytes.
use super::*;
pub(super) type Names = BTreeSet<(u64, String)>;
pub(super) type Attrs = Vec<(usize, Vec<u8>)>;

pub(super) fn fix(b: &mut [u8], signature: &[u8; 4]) -> Result<()> {
    if b.len() < 512 || !b.len().is_multiple_of(512) || &b[..4] != signature {
        return Err(Error::InvalidRecord);
    }
    let start = le16(b, 4) as usize;
    let count = le16(b, 6) as usize;
    if start < 8
        || !start.is_multiple_of(2)
        || count != b.len() / 512 + 1
        || start + 2 * count > 510
    {
        return Err(Error::InvalidRecord);
    }
    for i in 1..count {
        let end = i * 512;
        if b[end - 2..end] != b[start..start + 2] {
            return Err(Error::InvalidRecord);
        }
        b.copy_within(start + 2 * i..start + 2 * i + 2, end - 2);
    }
    Ok(())
}

pub(super) fn attr(a: &[u8]) -> Result<()> {
    if a.len() < 24 || le32(a, 4) as usize != a.len() || !a.len().is_multiple_of(8) || a[8] > 1 {
        return Err(Error::InvalidRecord);
    }
    let min = if a[8] == 0 { 24 } else { 64 };
    if a.len() < min {
        return Err(Error::InvalidRecord);
    }
    let name = le16(a, 10) as usize;
    let end = if a[9] > 0 {
        if name < min {
            return Err(Error::InvalidRecord);
        }
        name + 2 * a[9] as usize
    } else {
        min
    };
    if a[8] == 0 {
        let start = le16(a, 20) as usize;
        if start < end || start + le32(a, 16) as usize > a.len() {
            return Err(Error::InvalidRecord);
        }
    } else if (le16(a, 32) as usize) < end || le16(a, 32) as usize >= a.len() {
        return Err(Error::InvalidRecord);
    }
    Ok(())
}

pub(super) fn attributes(b: &[u8], size: usize) -> Result<Attrs> {
    parse_attrs(b, size, true)
}
fn parse_attrs(b: &[u8], size: usize, retain: bool) -> Result<Attrs> {
    if b.len() < 56 || &b[..4] != b"FILE" || le32(b, 28) as usize != size || le16(b, 16) == 0 {
        return Err(Error::InvalidRecord);
    }
    let mut p = le16(b, 20) as usize;
    let used = le32(b, 24) as usize;
    if p < 48
        || !p.is_multiple_of(8)
        || p < le16(b, 4) as usize + 2 * le16(b, 6) as usize
        || used > b.len().min(size)
    {
        return Err(Error::InvalidRecord);
    }
    let mut attrs = vec![];
    while p + 8 <= used {
        if le32(b, p) == u32::MAX {
            return Ok(attrs);
        }
        let end = p + le32(b, p + 4) as usize;
        if end > used {
            break;
        }
        attr(&b[p..end])?;
        if retain {
            attrs.push((p, b[p..end].to_vec()));
        }
        p = end;
    }
    Err(Error::InvalidRecord)
}
pub(super) fn value(a: &[u8]) -> Result<&[u8]> {
    if a[8] != 0 {
        return Err(Error::InvalidRecord);
    }
    let p = le16(a, 20) as usize;
    Ok(&a[p..p + le32(a, 16) as usize])
}
pub(super) fn text(bytes: &[u8]) -> Result<String> {
    if !bytes.len().is_multiple_of(2) {
        return Err(Error::InvalidRecord);
    }
    String::from_utf16(
        &bytes
            .as_chunks::<2>()
            .0
            .iter()
            .map(|u| le16(u, 0))
            .collect::<Vec<_>>(),
    )
    .map_err(|_| Error::InvalidRecord)
}
pub(super) fn named(a: &[u8]) -> Result<String> {
    let p = le16(a, 10) as usize;
    if a[9] == 0 {
        return Ok(String::new());
    }
    text(&a[p..p + a[9] as usize * 2])
}
pub(super) fn filename(v: &[u8]) -> Result<Option<(u64, String)>> {
    if v.len() < 66 || v[65] > 3 || v.len() < 66 + 2 * v[64] as usize {
        return Err(Error::InvalidRecord);
    }
    if v[65] == 2 {
        return Ok(None);
    }
    // Renames can leave bytes beyond the declared UTF-16 name.
    let s = text(&v[66..66 + 2 * v[64] as usize])?;
    if s.is_empty()
        || matches!(s.as_str(), "." | "..")
        || s.chars().any(|c| c.is_control() || "/\\:".contains(c))
    {
        return Ok(None);
    }
    Ok(Some((le64(v, 0), s)))
}
pub(super) fn names(attrs: &Attrs) -> Result<Names> {
    let mut out = Names::new();
    for (_, a) in attrs {
        if le32(a, 0) == 0x30 {
            if a[9] != 0 {
                return Err(Error::InvalidRecord);
            }
            if let Some(name) = filename(value(a)?)? {
                out.insert(name);
            }
        }
    }
    Ok(out)
}

#[derive(Clone, Debug)]
pub(super) struct Record {
    pub seq: u16,
    pub flags: u16,
    pub base: u64,
    pub attrs: Attrs,
}
impl Record {
    pub fn parse(b: &mut [u8], number: u64) -> Result<Self> {
        fix(b, b"FILE")?;
        if le32(b, 44) as u64 != number || le16(b, 4) < 48 {
            return Err(Error::InvalidRecord);
        }
        let flags = le16(b, 22);
        let base = le64(b, 32);
        // Keep the generation, but only validate ordinary live base attributes in place.
        let retain = number < 16 || flags & 3 != 1 || base != 0;
        Ok(Self {
            seq: le16(b, 16),
            flags,
            base,
            attrs: parse_attrs(b, b.len(), retain)?,
        })
    }
    pub fn live(&self) -> bool {
        self.flags & 1 != 0
    }
    pub fn dir(&self) -> bool {
        self.flags & 2 != 0
    }
    pub fn generation(&self) -> u16 {
        if self.live() { self.seq } else { self.seq - 1 }
    }
    pub fn reference(&self, id: u64) -> u64 {
        id | ((self.generation() as u64) << 48)
    }
}

#[derive(Clone, Copy, Debug)]
pub(super) struct Run {
    pub vcn: u64,
    pub lcn: Option<u64>,
    pub count: u64,
}

pub(super) fn runs(a: &[u8], clusters: u64, check_end: bool) -> Result<Vec<Run>> {
    attr(a)?;
    let flags = le16(a, 12);
    if a[8] != 1 || flags & !0x8000 != 0 || (flags == 0 && le16(a, 34) != 0) {
        return Err(Error::Unsupported);
    }
    let mut p = le16(a, 32) as usize;
    let mut vcn = le64(a, 16);
    let mut lcn = 0i128;
    let mut out = vec![];
    while p < a.len() {
        let tag = a[p];
        p += 1;
        if tag == 0 {
            if check_end && le64(a, 24) != vcn.wrapping_sub(1) {
                return Err(Error::InvalidRecord);
            }
            return Ok(out);
        }
        let n = (tag & 15) as usize;
        let d = (tag >> 4) as usize;
        if !(1..=8).contains(&n) || d > 8 || p + n + d > a.len() || (d == 0 && flags != 0x8000) {
            break;
        }
        let mut raw = [0; 8];
        raw[..n].copy_from_slice(&a[p..p + n]);
        p += n;
        let count = u64::from_le_bytes(raw);
        if count == 0 || count > clusters || vcn > clusters - count {
            return Err(Error::Bounds);
        }
        let location = if d == 0 {
            None
        } else {
            let mut delta = if a[p + d - 1] & 128 != 0 {
                [255; 8]
            } else {
                [0; 8]
            };
            delta[..d].copy_from_slice(&a[p..p + d]);
            p += d;
            lcn += i64::from_le_bytes(delta) as i128;
            if lcn <= 0 || lcn > (clusters - count) as i128 {
                return Err(Error::Bounds);
            }
            Some(lcn as u64)
        };
        out.push(Run {
            vcn,
            lcn: location,
            count,
        });
        vcn += count;
    }
    Err(Error::InvalidRecord)
}

pub(super) struct Stream {
    pub size: u64,
    pub valid: u64,
    pub runs: Vec<Run>,
    pub inline: Option<Vec<u8>>,
}
impl Stream {
    pub fn require_allocated(&self, r: &Reader<'_>, v: &Volume, bits: &Allocation) -> Result<()> {
        for span in &self.runs {
            let off = v.area.start() + span.lcn.ok_or(Error::InvalidTable)? * v.cluster;
            if let Some(run) = bits
                .free_runs(off..off + span.count * v.cluster, r.cancelled)
                .next()
            {
                run?;
                return Err(Error::InvalidTable);
            }
        }
        Ok(())
    }
    pub fn open(attrs: &Attrs, kind: u32, name: &str, v: &Volume) -> Result<Self> {
        let mut parts = vec![];
        for (_, a) in attrs {
            if le32(a, 0) == kind && named(a)? == name {
                parts.push(a)
            }
        }
        parts.sort_by_key(|a| le64(a, 16));
        let a = *parts.first().ok_or(Error::InvalidRecord)?;
        if a[8] == 0 {
            if parts.len() != 1 || le16(a, 12) != 0 {
                return Err(Error::Unsupported);
            }
            let bytes = value(a)?;
            let size = bytes.len() as u64;
            return Ok(Self {
                size,
                valid: size,
                runs: vec![],
                inline: Some(bytes.to_vec()),
            });
        }
        let (allocated, size, valid) = (le64(a, 40), le64(a, 48), le64(a, 56));
        if size > allocated || valid > size {
            return Err(Error::InvalidRecord);
        }
        let mut map = vec![];
        let mut ranges = vec![];
        let mut cursor = 0;
        for part in parts {
            if part[8] != 1 || le64(part, 16) != cursor || le16(part, 12) != le16(a, 12) {
                return Err(Error::InvalidRecord);
            }
            for run in runs(part, v.count, true)? {
                if let Some(lcn) = run.lcn {
                    ranges.push((lcn, lcn + run.count))
                }
                cursor += run.count;
                map.push(run);
            }
        }
        ranges.sort_unstable();
        if ranges.windows(2).any(|p| p[1].0 < p[0].1) {
            return Err(Error::Overlap);
        }
        if cursor * v.cluster != allocated {
            return Err(Error::InvalidRecord);
        }
        Ok(Self {
            size,
            valid,
            runs: map,
            inline: None,
        })
    }

    pub fn metadata(&self, r: &mut Reader<'_>, v: &Volume, limit: u64) -> Result<Vec<u8>> {
        if self.size > limit {
            return Err(Error::Limit);
        }
        if self.size != self.valid {
            return Err(Error::InvalidRecord);
        }
        let mut bytes = vec![0; self.size as usize];
        self.read_range(r, v, 0, &mut bytes)?;
        Ok(bytes)
    }

    pub fn read_range(
        &self,
        r: &mut Reader<'_>,
        v: &Volume,
        mut pos: u64,
        mut dst: &mut [u8],
    ) -> Result<()> {
        if pos
            .checked_add(dst.len() as u64)
            .is_none_or(|end| end > self.valid)
        {
            return Err(Error::InvalidRecord);
        }
        if let Some(data) = &self.inline {
            dst.copy_from_slice(&data[pos as usize..pos as usize + dst.len()]);
            return Ok(());
        }
        for run in &self.runs {
            if dst.is_empty() {
                break;
            }
            let start = run.vcn * v.cluster;
            let end = start + run.count * v.cluster;
            if pos >= end {
                continue;
            }
            let within = pos.checked_sub(start).ok_or(Error::InvalidTable)?;
            let off = run.lcn.ok_or(Error::InvalidRecord)? * v.cluster + within;
            let n = (end - pos).min(dst.len() as u64) as usize;
            for (i, buf) in dst[..n].chunks_mut(1 << 20).enumerate() {
                r.read(v.area, off + (i << 20) as u64, buf)?;
            }
            pos += n as u64;
            dst = &mut dst[n..];
        }
        if !dst.is_empty() {
            return Err(Error::InvalidTable);
        }
        Ok(())
    }
}

// Follow only extensions explicitly listed by the base record. Both directions
// must name the same generation. Unlisted attributes never supply file data.
pub(super) fn joined(
    r: &mut Reader<'_>,
    v: &Volume,
    records: &Records,
    number: u64,
) -> Result<Attrs> {
    let base = records.get(number).ok_or(Error::InvalidRecord)?;
    if !base.attrs.iter().any(|(_, a)| le32(a, 0) == 0x20) {
        return Ok(base.attrs.clone());
    }
    let list = Stream::open(&base.attrs, 0x20, "", v)?.metadata(r, v, 1 << 20)?;
    let mut out = vec![];
    let mut p = 0;
    let mut seen = BTreeSet::new();
    while p < list.len() {
        let a = &list[p..];
        if a.len() < 26 {
            return Err(Error::InvalidRecord);
        }
        let n = le16(a, 4) as usize;
        let offset = a[7] as usize;
        if n < 26
            || !n.is_multiple_of(8)
            || n > a.len()
            || (a[6] != 0 && (offset < 26 || offset + 2 * a[6] as usize > n))
        {
            return Err(Error::InvalidRecord);
        }
        let name = if a[6] == 0 {
            String::new()
        } else {
            text(&a[offset..offset + a[6] as usize * 2])?
        };
        let reference = le64(a, 16);
        let id = reference & MASK;
        let target = records.get(id).ok_or(Error::InvalidRecord)?;
        if reference != target.reference(id)
            || target.live() != base.live()
            || (id != number && target.base != base.reference(number))
        {
            return Err(Error::InvalidRecord);
        }
        let mut matches = target.attrs.iter().filter(|(_, b)| {
            le32(b, 0) == le32(a, 0)
                && le16(b, 14) == le16(a, 24)
                && named(b).ok().as_ref() == Some(&name)
                && (if b[8] == 0 { 0 } else { le64(b, 16) }) == le64(a, 8)
        });
        let (at, b) = matches.next().ok_or(Error::InvalidRecord)?;
        if matches.next().is_some() || !seen.insert((id, *at)) {
            return Err(Error::InvalidRecord);
        }
        out.push((*at, b.clone()));
        p += n;
    }
    if base
        .attrs
        .iter()
        .any(|(off, a)| le32(a, 0) != 0x20 && !seen.contains(&(number, *off)))
    {
        return Err(Error::InvalidRecord);
    }
    Ok(out)
}
