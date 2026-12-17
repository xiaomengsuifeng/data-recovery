//! Live $I30 keys are additional name evidence only. Slack or an obsolete
//! reference must not authorize extraction or promote a reused record.
use super::*;
pub(super) type Choices = BTreeMap<u64, Names>;

pub(super) fn plausible(path: &str) -> bool {
    !path.contains(['?', '*', '<', '>', '|', '"'])
        && !path
            .split('/')
            .nth(1)
            .is_some_and(|root| root.eq_ignore_ascii_case("$OrphanFiles"))
}

fn entries(
    b: &[u8],
    parent: u64,
    keys: &mut Vec<(u64, String)>,
    children: &mut Vec<u64>,
) -> Result<()> {
    if b.len() < 16 {
        return Err(Error::InvalidRecord);
    }
    let mut p = le32(b, 0) as usize;
    let end = le32(b, 4) as usize;
    if p < 16
        || !p.is_multiple_of(8)
        || end > le32(b, 8) as usize
        || le32(b, 8) as usize > b.len()
        || b[12] > 1
    {
        return Err(Error::InvalidRecord);
    }
    while p + 16 <= end {
        let n = le16(b, p + 8) as usize;
        let len = le16(b, p + 10) as usize;
        let flags = le16(b, p + 12);
        let child = flags & 1 != 0;
        if flags > 3
            || child != (b[12] == 1)
            || n < 16 + len + 8 * usize::from(child)
            || !n.is_multiple_of(8)
            || p + n > end
        {
            break;
        }
        if child {
            children.push(le64(b, p + n - 8))
        }
        if flags & 2 != 0 {
            return if len == 0 && p + n == end {
                Ok(())
            } else {
                Err(Error::InvalidRecord)
            };
        }
        if let Some((reference, name)) = filename(&b[p + 16..p + 16 + len])? {
            if parent != reference {
                return Err(Error::InvalidRecord);
            }
            keys.push((le64(b, p), name));
        }
        p += n;
    }
    Err(Error::InvalidRecord)
}

pub(super) fn directory(
    r: &mut Reader<'_>,
    v: &Volume,
    parent: u64,
    attrs: &Attrs,
    allocation: &Allocation,
) -> Result<Vec<(u64, String)>> {
    let mut keys = vec![];
    let mut todo = vec![];
    let root = Stream::open(attrs, 0x90, "$I30", v)?
        .inline
        .ok_or(Error::InvalidRecord)?;
    if root.len() < 32
        || le32(&root, 0) != 0x30
        || le32(&root, 4) != 1
        || le32(&root, 8) as usize != v.index
    {
        return Err(Error::InvalidRecord);
    }
    entries(&root[16..], parent, &mut keys, &mut todo)?;
    if !todo.is_empty() {
        let index = Stream::open(attrs, 0xa0, "$I30", v)?;
        let bitmap = Stream::open(attrs, 0xb0, "$I30", v)?;
        index.require_allocated(r, v, allocation)?;
        bitmap.require_allocated(r, v, allocation)?;
        let blocks = index.metadata(r, v, 64 << 20)?;
        let bits = bitmap.metadata(r, v, 1 << 20)?;
        let unit = if v.cluster > v.index as u64 {
            v.sector as u64
        } else {
            v.cluster
        };
        let mut seen = BTreeSet::new();
        while let Some(vcn) = todo.pop() {
            r.checkpoint()?;
            if !seen.insert(vcn) {
                return Err(Error::Cycle);
            }
            let p = vcn.checked_mul(unit).ok_or(Error::Overflow)? as usize;
            let n = p / v.index;
            if !p.is_multiple_of(v.index)
                || p >= blocks.len()
                || v.index > blocks.len() - p
                || bits.get(n / 8).is_none_or(|b| b & (1 << (n % 8)) == 0)
            {
                return Err(Error::Bounds);
            }
            let mut block = blocks[p..p + v.index].to_vec();
            fix(&mut block, b"INDX")?;
            if le64(&block, 16) != vcn {
                return Err(Error::InvalidRecord);
            }
            entries(&block[24..], parent, &mut keys, &mut todo)?;
        }
    }
    Ok(keys)
}
pub(super) fn path(root: u64, names: &Names, choices: &Choices) -> Option<String> {
    let mut visited = BTreeSet::new();
    let mut parts = vec![];
    let mut names = names;
    for _ in 0..64 {
        if names.len() != 1 {
            return None;
        }
        let (parent, name) = names.first()?;
        parts.push(name.as_str());
        if *parent == root {
            parts.reverse();
            return Some("/".to_string() + &parts.join("/"));
        }
        if !visited.insert(*parent) {
            return None;
        }
        names = choices.get(parent)?;
    }
    None
}
