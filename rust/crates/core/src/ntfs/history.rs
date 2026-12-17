//! Read-only evidence from $LogFile 1.1. No replay into the source.
use super::*;
const PAGE: usize = 4096;
const RECORD: usize = 1024;
const MAX_ROWS: usize = 100_000;

fn restart(log: &[u8]) -> Result<(u32, u32)> {
    let mut selected = None;
    for b in log.as_chunks::<PAGE>().0.iter().take(2) {
        let mut p = b.to_vec();
        if fix(&mut p, b"RSTR").is_err() {
            continue;
        }
        let a = le16(&p, 24) as usize;
        if le32(&p, 16) != 4096
            || le32(&p, 20) != 4096
            || le16(&p, 28) != 1
            || le16(&p, 26) != 1
            || !(32..=PAGE - 160).contains(&a)
        {
            continue;
        }
        let bits = 64u32.saturating_sub(le32(&p, a + 16));
        let c = a + le16(&p, a + 22) as usize;
        if !(16..=32).contains(&bits)
            || le64(&p, a + 24) != log.len() as u64
            || (8usize << bits) < log.len()
            || le16(&p, a + 36) != 48
            || le16(&p, a + 38) != 64
            || le16(&p, a + 8) != 1
            || !(a + 40..=PAGE - 96).contains(&c)
            || le32(&p, c + 28) != 8
            || &p[c + 32..c + 40] != b"N\0T\0F\0S\0"
        {
            continue;
        }
        let layout = (bits, le16(&p, c + 20) as u32);
        if selected.is_some_and(|old| old != layout) {
            return Err(Error::InvalidTable);
        }
        selected = Some(layout);
    }
    selected.ok_or(Error::Unsupported)
}

struct Row {
    lsn: u64,
    prev: u64,
    epoch: u64,
    tx: u32,
    redo: u16,
    undo: u16,
    off: usize,
    at: usize,
    sector: u64,
    vcn: u64,
    lcns: Vec<u64>,
    new: Vec<u8>,
    old: Vec<u8>,
    len: usize,
}

fn decode(pages: &[Option<&[u8]>], base: usize, pos: usize, bits: u32) -> Option<Row> {
    let p = pages[base]?;
    let h = &p[pos..];
    let lsn = le64(h, 0);
    let epoch = lsn >> bits;
    let n = le32(h, 24) as usize;
    let flags = le16(h, 40);
    let tx = le32(h, 36);
    if le64(p, 8) >> bits != epoch
        || le64(p, 8) < lsn
        || !(40..=65536).contains(&n)
        || flags & !7 != 0
        || tx == 0
    {
        return None;
    }
    let mut data = p[pos + 48..PAGE.min(pos + 48 + n)].to_vec();
    let mut last = base;
    let mut end = pos + 48 + data.len();
    while data.len() < n && flags & 1 != 0 {
        last += 1;
        if last == pages.len() {
            last = 4
        }
        if last == base {
            return None;
        }
        let page = pages[last]?;
        if le64(page, 8) < lsn || le64(page, 8) >> bits != epoch + u64::from(last < base) {
            return None;
        }
        end = PAGE.min(64 + n - data.len());
        data.extend_from_slice(&page[64..end]);
    }
    let page = pages[last]?;
    if data.len() != n || end > le16(page, 24) as usize || le64(page, 32) < lsn {
        return None;
    }
    let count = le16(&data, 14) as usize;
    let min = 32 + 8 * count.max(1);
    if count > 16 || min > n {
        return None;
    }
    let operand = |op: u16, offset: usize| {
        let start = le16(&data, offset) as usize;
        let size = le16(&data, offset + 2) as usize;
        if op == 37 || size == 0 {
            return Some(vec![]);
        }
        if start < min {
            return None;
        }
        Some(data.get(start..start + size)?.to_vec())
    };
    let redo = le16(&data, 0);
    let undo = le16(&data, 2);
    Some(Row {
        lsn,
        prev: le64(h, 8),
        epoch,
        tx,
        redo,
        undo,
        off: le16(&data, 16) as usize,
        at: le16(&data, 18) as usize,
        sector: le16(&data, 20) as u64,
        vcn: le64(&data, 24),
        lcns: (0..count).map(|i| le64(&data, 32 + 8 * i)).collect(),
        new: operand(redo, 4)?,
        old: operand(undo, 8)?,
        len: le16(&data, 6) as usize,
    })
}

fn closed(rows: &BTreeMap<u64, Row>) -> Result<BTreeSet<u64>> {
    let mut valid = BTreeSet::new();
    let mut steps = 0;
    for end in rows.values().filter(|row| row.redo == 27) {
        let mut row = end;
        let mut chain = vec![];
        while row.tx == end.tx {
            steps += 1;
            if steps > 4 * MAX_ROWS {
                return Err(Error::Limit);
            }
            if row.redo == 1 || (row.undo == 1 && !matches!(row.redo, 24 | 27)) {
                break;
            }
            chain.push(row.lsn);
            if row.prev == 0 {
                valid.extend(chain);
                break;
            }
            if row.prev >= row.lsn {
                break;
            }
            let Some(previous) = rows.get(&row.prev) else {
                break;
            };
            row = previous;
        }
    }
    Ok(valid)
}

fn records(r: &Reader<'_>, mut log: Vec<u8>, stats: &mut Stats) -> Result<BTreeMap<u64, Row>> {
    if log.len() < 5 * PAGE || !log.len().is_multiple_of(PAGE) {
        return Err(Error::InvalidTable);
    }
    let (bits, client) = restart(&log)?;
    let mask = (1u64 << bits) - 1;
    let mut pages: Vec<Option<&[u8]>> = vec![None; log.len() / PAGE];
    for (i, p) in log.as_chunks_mut::<PAGE>().0.iter_mut().enumerate().skip(4) {
        r.checkpoint()?;
        if &p[..4] != b"RCRD" {
            continue;
        }
        if fix(p, b"RCRD").is_err() || le16(p, 4) != 40 || !(64..=4096).contains(&le16(p, 24)) {
            stats.note(i as u64, "log_page", Error::InvalidRecord);
            continue;
        }
        stats.log_pages += 1;
        pages[i] = Some(&*p);
    }
    let mut rows = BTreeMap::new();
    let mut bytes = 0;
    for (i, page) in pages.iter().enumerate() {
        r.checkpoint()?;
        let Some(p) = page else { continue };
        for pos in (64..=PAGE - 48).step_by(8) {
            let lsn = le64(p, pos);
            if (lsn & mask) * 8 != (i * PAGE + pos) as u64
                || le32(p, pos + 32) != 1
                || le32(p, pos + 28) != client
            {
                continue;
            }
            if let Some(row) = decode(&pages, i, pos, bits) {
                bytes += row.new.len() + row.old.len();
                if rows.len() >= MAX_ROWS || bytes > 128 << 20 {
                    return Err(Error::Limit);
                }
                rows.insert(lsn, row);
            } else {
                stats.note(lsn, "log_record", Error::InvalidRecord)
            }
        }
    }
    stats.log_records = rows.len() as u64;
    Ok(rows)
}

struct Generation {
    id: u64,
    seq: u16,
    dir: bool,
    attrs: Attrs,
    names: Names,
    lsns: Vec<u64>,
    ended: bool,
    invalid: bool,
}
impl Generation {
    fn init(id: u64, row: &Row) -> Result<Self> {
        let b = &row.new;
        let attrs = attributes(b, RECORD)?;
        if row.off != 0
            || le32(b, 44) as u64 != id
            || le16(b, 22) & 1 == 0
            || le64(b, 32) != 0
            || attrs.is_empty()
        {
            return Err(Error::InvalidRecord);
        }
        Ok(Self {
            id,
            seq: le16(b, 16),
            dir: le16(b, 22) & 2 != 0,
            names: names(&attrs)?,
            attrs,
            lsns: vec![row.lsn],
            ended: false,
            invalid: false,
        })
    }
    fn reference(&self) -> u64 {
        self.id | ((self.seq as u64) << 48)
    }
    fn end(&self) -> Result<usize> {
        self.attrs
            .last()
            .map(|(off, a)| off + a.len())
            .ok_or(Error::InvalidRecord)
    }
    fn update(&mut self, row: &Row, clusters: u64) -> Result<()> {
        match row.redo {
            3 => {
                self.ended = true;
                return Ok(());
            }
            0 => return Ok(()),
            _ if self.ended => return Err(Error::InvalidRecord),
            _ => {}
        }
        let found = self.attrs.iter().position(|(off, _)| *off == row.off);
        if self.dir {
            if matches!(row.redo, 12 | 13 | 17 | 19 | 33)
                || (row.redo == 7 && found.is_some_and(|i| le32(&self.attrs[i].1, 0) == 0x10))
            {
                return Ok(());
            }
            return Err(Error::Unsupported);
        }
        match row.redo {
            37 if row.off >= self.end()? + 8 && row.off + row.len <= RECORD => return Ok(()),
            5 => {
                attr(&row.new)?;
                if found.is_none() && row.off != self.end()? {
                    return Err(Error::InvalidRecord);
                }
                let i = found.unwrap_or(self.attrs.len());
                for (off, _) in &mut self.attrs[i..] {
                    *off += row.new.len()
                }
                self.attrs.insert(i, (row.off, row.new.clone()));
            }
            6 => {
                let i = found.ok_or(Error::InvalidRecord)?;
                if self.attrs[i].1 != row.old {
                    return Err(Error::InvalidRecord);
                }
                self.attrs.remove(i);
                for (off, _) in &mut self.attrs[i..] {
                    *off -= row.old.len()
                }
            }
            7 | 9 | 11 => {
                let a = &mut self.attrs[found.ok_or(Error::InvalidRecord)?].1;
                if row.redo == 11 {
                    if a[8] != 1 || row.new.len() != 24 || row.old.len() != 24 {
                        return Err(Error::InvalidRecord);
                    }
                    for (i, p) in [(0, 40), (8, 56), (16, 48)] {
                        if row.old[i..i + 8] != a[p..p + 8] {
                            return Err(Error::InvalidRecord);
                        }
                        a[p..p + 8].copy_from_slice(&row.new[i..i + 8]);
                    }
                } else {
                    let end = row.at + row.len;
                    if row.len != row.old.len()
                        || end > a.len()
                        || row.at < 24
                        || (row.redo == 7 && a[8] != 0)
                        || (row.redo == 9
                            && (a[8] != 1
                                || row.at < le16(a, 32) as usize
                                || a[row.at..end] != row.old))
                    {
                        return Err(Error::InvalidRecord);
                    }
                    a[row.at..end].copy_from_slice(&row.new);
                    if row.redo == 9 {
                        let n = runs(a, clusters, false)?
                            .iter()
                            .map(|run| run.count)
                            .sum::<u64>();
                        a[24..32].copy_from_slice(&n.wrapping_sub(1).to_le_bytes());
                    }
                }
            }
            _ => return Err(Error::Unsupported),
        }
        if self.end()? + 8 > RECORD || names(&self.attrs)? != self.names {
            return Err(Error::InvalidRecord);
        }
        if row.redo != 7 {
            self.lsns.push(row.lsn)
        }
        Ok(())
    }
}

fn target(row: &Row, mft: &Stream, cluster: u64) -> Option<u64> {
    if row.lcns.is_empty() || row.sector * 512 >= cluster {
        return None;
    }
    let address = row
        .vcn
        .checked_mul(cluster)?
        .checked_add(row.sector * 512)?;
    if address.checked_add(RECORD as u64)? > mft.size || address % RECORD as u64 != 0 {
        return None;
    }
    for (i, &lcn) in row.lcns.iter().enumerate() {
        let vcn = row.vcn + i as u64;
        let idx = mft.runs.partition_point(|r| r.vcn + r.count <= vcn);
        let run = mft.runs.get(idx)?;
        if vcn < run.vcn || run.lcn? + vcn - run.vcn != lcn {
            return None;
        }
    }
    Some(address / RECORD as u64)
}

pub(super) fn scan(r: &mut Reader<'_>, table: &Table, cat: &mut Catalog) -> Result<()> {
    let v = &cat.volume;
    if v.sector != 512 || v.record != RECORD || v.cluster < 1024 {
        return Err(Error::Unsupported);
    }
    let entry = table
        .records
        .get(2)
        .filter(|e| e.live() && !e.dir() && e.base == 0)
        .ok_or(Error::InvalidTable)?;
    let stream = Stream::open(&entry.attrs, 0x80, "", v)?;
    stream.require_allocated(r, v, &table.bits)?;
    let log = stream.metadata(r, v, META)?;
    let rows = records(r, log, &mut cat.stats)?;
    let valid = closed(&rows)?;
    cat.stats.closed_records = valid.len() as u64;
    let mut active = BTreeMap::<u64, usize>::new();
    let mut states = Vec::<Generation>::new();
    let mut counts = BTreeMap::new();
    let mut epoch = None;
    for row in rows.values() {
        r.checkpoint()?;
        if epoch != Some(row.epoch) {
            epoch = Some(row.epoch);
            active.clear()
        }
        let Some(id) = target(row, &table.mft, v.cluster) else {
            continue;
        };
        if row.redo == 2 {
            active.remove(&id);
            if !valid.contains(&row.lsn) {
                continue;
            }
            match Generation::init(id, row) {
                Ok(state) => {
                    *counts.entry(state.reference()).or_insert(0usize) += 1;
                    active.insert(id, states.len());
                    states.push(state);
                }
                Err(e) => cat.stats.note(id, "log_initialization", e),
            }
        } else if let Some(&i) = active.get(&id) {
            let state = &mut states[i];
            if !state.invalid && (!valid.contains(&row.lsn) || state.update(row, v.count).is_err())
            {
                state.invalid = true;
                cat.stats.note(id, "log_update", Error::InvalidRecord)
            }
        }
    }
    cat.stats.generations = states.len() as u64;
    let mut dirs = index::Choices::new();
    for (id, e) in table.records.iter() {
        if e.live()
            && e.dir()
            && e.base == 0
            && let Ok(n) = names(&e.attrs)
        {
            dirs.insert(e.reference(id), n);
        }
    }
    for s in &states {
        if s.dir && !s.invalid {
            dirs.entry(s.reference())
                .or_default()
                .extend(s.names.iter().cloned())
        }
    }
    for s in states {
        r.checkpoint()?;
        let Some(now) = table.records.get(s.id) else {
            continue;
        };
        if s.dir
            || s.id < 16
            || now.generation() <= s.seq
            || s.invalid
            || counts[&s.reference()] != 1
        {
            continue;
        }
        let data = Stream::open(&s.attrs, 0x80, "", &cat.volume);
        let data = match data {
            Ok(d)
                if d.inline.is_none()
                    && d.runs.iter().all(|run| run.lcn.is_some())
                    && d.valid > 0
                    && d.size <= 256 << 20
                    && !s.attrs.iter().any(|(_, a)| {
                        matches!(le32(a, 0), 0x20 | 0xc0)
                            || (le32(a, 0) == 0x10
                                && !value(a)
                                    .is_ok_and(|si| si.len() >= 36 && le32(si, 32) & 0x4c00 == 0))
                    }) =>
            {
                d
            }
            _ => {
                cat.stats.note(s.id, "historical_data", Error::Unsupported);
                continue;
            }
        };
        let mut f = File::new("ntfs_log", data.size);
        f.record = Some(s.id);
        f.sequence = s.seq;
        f.name = s.names.first().map(|p| p.1.clone());
        f.path = index::path(table.root, &s.names, &dirs).filter(|path| {
            index::plausible(path)
                && !path
                    .split('/')
                    .nth(1)
                    .is_some_and(|root| root.eq_ignore_ascii_case("$Recycle.Bin"))
        });
        f.observed = Some(format!(
            "/Historical/NTFS/record-{}-seq-{}-{}",
            s.id, s.seq, s.lsns[0]
        ));
        f.evidence = if f.path.is_some() {
            "historical_ntfs_log_association_unverified"
        } else {
            "historical_name_only"
        };
        f.evidence_lsns = s.lsns;
        cat.surviving(r, &table.bits, f, data)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pages() -> ([u8; PAGE], [u8; PAGE]) {
        let mut a = [0; PAGE];
        let mut b = [0; PAGE];
        let at = PAGE - 80;
        let lsn = (1u64 << 20) + ((4 * PAGE + at) / 8) as u64;
        a[8..16].copy_from_slice(&lsn.to_le_bytes());
        b[8..16].copy_from_slice(&lsn.to_le_bytes());
        b[32..40].copy_from_slice(&lsn.to_le_bytes());
        b[24] = 80;
        let h = &mut a[at..];
        h[..8].copy_from_slice(&lsn.to_le_bytes());
        h[24] = 48;
        h[36] = 7;
        h[40] = 1;
        h[48] = 5;
        h[52] = 40;
        h[54] = 8;
        h[62] = 1;
        b[64] = 10;
        b[72..80].copy_from_slice(b"complete");
        (a, b)
    }

    fn row(a: &[u8], b: Option<&[u8]>) -> Option<Row> {
        decode(&[None, None, None, None, Some(a), b], 4, PAGE - 80, 20)
    }

    #[test]
    fn split_record_needs_a_complete_continuation_in_the_same_generation() {
        let (a, b) = pages();
        assert_eq!(row(&a, Some(&b)).unwrap().new, b"complete");
        assert!(row(&a, None).is_none());
        for (pos, value) in [(24, 79), (10, 32), (34, 0)] {
            let mut bad = b;
            bad[pos] = value;
            assert!(row(&a, Some(&bad)).is_none());
        }
        for (pos, value) in [(40, 0), (54, 9), (52, 39), (62, 17)] {
            let mut bad = a;
            bad[PAGE - 80 + pos] = value;
            assert!(row(&bad, Some(&b)).is_none())
        }
    }

    #[test]
    fn only_closed_chains_of_one_transaction_survive() {
        let (a, b) = pages();
        let make = |lsn, prev, redo| Row {
            lsn,
            prev,
            redo,
            ..row(&a, Some(&b)).unwrap()
        };
        let mut rows = BTreeMap::from([(2, make(2, 0, 5)), (3, make(3, 2, 27))]);
        assert_eq!(closed(&rows).unwrap(), BTreeSet::from([2, 3]));
        for bad in [
            make(2, 1, 5),
            make(2, 3, 5),
            make(2, 0, 1),
            Row {
                undo: 1,
                ..make(2, 0, 5)
            },
            Row {
                tx: 8,
                ..make(2, 0, 5)
            },
        ] {
            rows.insert(2, bad);
            assert!(closed(&rows).unwrap().is_empty());
        }
        rows.remove(&3);
        assert!(closed(&rows).unwrap().is_empty());
    }

    #[test]
    fn logged_location_must_match_the_current_mft_mapping() {
        let (a, b) = pages();
        let mut row = row(&a, Some(&b)).unwrap();
        let mft = Stream {
            size: 8192,
            valid: 8192,
            inline: None,
            runs: vec![Run {
                vcn: 0,
                lcn: Some(10),
                count: 2,
            }],
        };
        row.sector = 6;
        row.lcns.push(11);
        assert_eq!(target(&row, &mft, 4096), Some(3));
        row.lcns[1] = 12;
        assert_eq!(target(&row, &mft, 4096), None);
        row.lcns.pop();
        for sector in [1, 7, 8] {
            row.sector = sector;
            assert_eq!(target(&row, &mft, 4096), None);
        }
        row.sector = 0;
        row.vcn = u64::MAX;
        assert_eq!(target(&row, &mft, 4096), None);
    }
}
