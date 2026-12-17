use shihui_core::{Error, Format, Layout, Partition, Reader, Result, Source, inspect};

struct Disk {
    data: Vec<u8>,
    reads: Vec<(u64, usize)>,
}

impl Source for Disk {
    fn size(&self) -> u64 {
        self.data.len() as u64
    }
    fn read_at(&mut self, at: u64, dst: &mut [u8]) -> Result<usize> {
        self.reads.push((at, dst.len()));
        assert!(
            at + dst.len() as u64 <= self.size(),
            "out-of-device request"
        );
        dst.copy_from_slice(&self.data[at as usize..at as usize + dst.len()]);
        Ok(dst.len())
    }
}

fn run(data: &[u8], size: u32, at: Option<u64>) -> Result<Vec<Partition>> {
    let mut disk = Disk {
        data: data.to_vec(),
        reads: vec![],
    };
    let result = inspect(&mut Reader::new(&mut disk, &|| false)?, size, at);
    assert_eq!(data, disk.data);
    result
}

fn entry(b: &mut [u8], index: usize, kind: u8, lba: u32, count: u32) {
    b[510..512].copy_from_slice(&[0x55, 0xaa]);
    let base = 446 + 16 * index;
    b[base + 4] = kind;
    b[base + 8..base + 12].copy_from_slice(&lba.to_le_bytes());
    b[base + 12..base + 16].copy_from_slice(&count.to_le_bytes());
}
fn put(b: &mut [u8], p: usize, n: u64) {
    b[p..p + 8].copy_from_slice(&n.to_le_bytes());
}
fn boot(b: &mut [u8], sector: usize, count: u64) {
    b[3..11].copy_from_slice(b"NTFS    ");
    b[11..13].copy_from_slice(&(sector as u16).to_le_bytes());
    put(b, 40, count);
    b[510..512].copy_from_slice(&[0x55, 0xaa]);
}

fn gpt(s: usize) -> Vec<u8> {
    let mut b = vec![0; 160 * s];
    entry(&mut b, 0, 238, 1, 159);
    b[s..s + 8].copy_from_slice(b"EFI PART");
    b[s + 10] = 1;
    b[s + 12] = 92;
    for (p, n) in [(24, 1), (32, 159), (40, 34), (48, 125), (72, 2)] {
        put(&mut b, s + p, n);
    }
    b[s + 80] = 128;
    b[s + 84] = 128;
    b[s * 2] = 1;
    put(&mut b, s * 2 + 32, 40);
    put(&mut b, s * 2 + 40, 103);
    let crc = crc32fast::hash(&b[2 * s..2 * s + 16384]);
    b[s + 88..s + 92].copy_from_slice(&crc.to_le_bytes());
    header_crc(&mut b[s..]);
    boot(&mut b[40 * s..], s, 64);
    b
}

fn header_crc(header: &mut [u8]) {
    header[16..20].fill(0);
    let crc = crc32fast::hash(&header[..92]);
    header[16..20].copy_from_slice(&crc.to_le_bytes());
}

#[test]
fn all_sector_sizes_and_exact_volume_ends() {
    for size in [512, 1024, 2048, 4096] {
        let s = size as usize;
        let mut b = vec![0; 64 * s];
        boot(&mut b, s, 64);
        let raw = run(&b, size, None).unwrap();
        assert_eq!(
            (raw[0].layout, raw[0].format, raw[0].volume_bytes),
            (Layout::Raw, Format::Ntfs, 64 * s as u64)
        );
        let mut m = vec![0; 4 * s];
        m.extend_from_slice(&b);
        assert_eq!(run(&m, size, Some(4)).unwrap()[0].layout, Layout::Raw);
        entry(&mut m, 0, 7, 4, 64);
        assert_eq!(run(&m, size, Some(4)).unwrap()[0].layout, Layout::Mbr);
        entry(&mut m, 0, 7, 4, 63);
        assert_eq!(run(&m, size, None), Err(Error::Bounds));
        let mut e = vec![0; 10 * s];
        entry(&mut e, 0, 15, 2, 72);
        entry(&mut e[2 * s..], 0, 7, 8, 64);
        e.extend_from_slice(&b);
        assert_eq!(run(&e, size, Some(10)).unwrap()[0].layout, Layout::Ebr);
        entry(&mut e, 0, 15, 2, 71);
        assert_eq!(run(&e, size, None), Err(Error::Bounds));
        let mut g = gpt(s);
        let p = run(&g, size, None).unwrap();
        assert_eq!(
            (p[0].layout, p[0].offset, p[0].container_bytes),
            (Layout::Gpt, 40, 64 * s as u64)
        );
        put(&mut g, 40 * s + 40, 65);
        assert_eq!(run(&g, size, None), Err(Error::Bounds));
    }
}

#[test]
fn no_guessing_after_gpt_damage() {
    for (count, stride) in [(0u32, 128u32), (4097, 128), (1, 127), (1, 4097), (1, 192)] {
        let mut b = gpt(512);
        b[592..596].copy_from_slice(&count.to_le_bytes());
        b[596..600].copy_from_slice(&stride.to_le_bytes());
        header_crc(&mut b[512..]);
        assert_eq!(run(&b, 512, None), Err(Error::Limit));
    }
    for pos in [512 + 24, 1024 + 8] {
        let mut b = gpt(512);
        b[pos] ^= 1;
        assert_eq!(run(&b, 512, Some(40)), Err(Error::BadCrc));
    }
    let mut b = gpt(512);
    b[512] = 0;
    assert_eq!(run(&b, 512, Some(40)), Err(Error::InvalidTable));
    for (pos, value, error) in [
        (72, u64::MAX, Error::Overflow),
        (72, 159, Error::Bounds),
        (40, 2, Error::InvalidTable),
        (80, 4097, Error::Limit),
    ] {
        let mut b = gpt(512);
        put(&mut b, 512 + pos, value);
        header_crc(&mut b[512..]);
        assert_eq!(run(&b, 512, None), Err(error));
    }
}

#[test]
fn ebr_link_base_cycle_and_damage() {
    let mut b = vec![0; 128 * 512];
    entry(&mut b, 0, 5, 8, 120);
    entry(&mut b[8 * 512..], 0, 7, 1, 31);
    entry(&mut b[8 * 512..], 1, 5, 32, 88);
    entry(&mut b[40 * 512..], 0, 7, 1, 87);
    boot(&mut b[9 * 512..], 512, 31);
    boot(&mut b[41 * 512..], 512, 87);
    let v = run(&b, 512, None).unwrap();
    assert_eq!((v.len(), v[1].offset), (2, 41));
    entry(&mut b[40 * 512..], 1, 5, 32, 88);
    assert_eq!(run(&b, 512, None), Err(Error::Cycle));
    entry(&mut b[40 * 512..], 1, 5, 120, 1);
    assert_eq!(run(&b, 512, None), Err(Error::Bounds));
    b[40 * 512 + 510] = 0;
    assert_eq!(run(&b, 512, None), Err(Error::InvalidTable));
}

#[test]
fn empty_short_bad_entries_and_manual_offset() {
    assert_eq!(run(&[], 512, None), Err(Error::Empty));
    assert_eq!(run(&[0; 511], 512, None), Err(Error::Bounds));
    let mut b = vec![0; 128 * 512];
    entry(&mut b, 0, 7, 8, 120);
    boot(&mut b[8 * 512..], 512, 120);
    boot(&mut b[9 * 512..], 512, 119);
    for at in [0, 9, 128] {
        assert_eq!(run(&b, 512, Some(at)), Err(Error::Bounds));
    }
    entry(&mut b, 1, 7, 9, 119);
    assert_eq!(run(&b, 512, None), Err(Error::Overlap));
    entry(&mut b, 1, 7, 9, 0);
    assert_eq!(run(&b, 512, None), Err(Error::InvalidTable));
    b[510] = 0;
    assert_eq!(run(&b, 512, Some(8)), Err(Error::InvalidTable));
}

#[test]
fn invalid_table_never_reads_the_rejected_offset() {
    let mut disk = Disk {
        data: vec![0; 2048],
        reads: vec![],
    };
    entry(&mut disk.data, 0, 7, u32::MAX, 1);
    assert_eq!(
        inspect(&mut Reader::new(&mut disk, &|| false).unwrap(), 512, None),
        Err(Error::Bounds)
    );
    assert_eq!(disk.reads, [(0, 512)]);
    let mut b = vec![0; 1024];
    boot(&mut b, 512, u64::MAX);
    assert_eq!(run(&b, 512, None), Err(Error::Overflow));
    boot(&mut b, 512, 0);
    assert_eq!(run(&b, 512, None), Err(Error::InvalidVolume));
}

#[test]
fn ntfs_boot_code_needs_exact_backup_and_no_plausible_partition() {
    let mut b = vec![0; 512 * 16];
    boot(&mut b, 512, 15);
    entry(&mut b, 0, 0x72, 1_920_221_984, 1_816_210_284);
    assert_eq!(run(&b, 512, None), Err(Error::InvalidTable));
    b.copy_within(0..512, 15 * 512);
    assert_eq!(run(&b, 512, None).unwrap()[0].layout, Layout::Raw);
    for (kind, lba) in [(0x72, 1), (7, u32::MAX), (238, u32::MAX)] {
        entry(&mut b, 0, kind, lba, 1);
        b.copy_within(0..512, 15 * 512);
        assert_eq!(run(&b, 512, None), Err(Error::InvalidTable))
    }
}

#[test]
fn conflicting_volume_cannot_hide_a_table() {
    let mut b = gpt(512);
    boot(&mut b, 512, 160);
    b[512 + 24] ^= 1;
    assert_eq!(run(&b, 512, None), Err(Error::InvalidTable));
    entry(&mut b, 0, 7, 40, 64);
    assert_eq!(run(&b, 512, Some(0)), Err(Error::InvalidTable));
    b[446..510].fill(0xcc); // ordinary boot code, not valid entries
    assert_eq!(run(&b, 512, None).unwrap()[0].layout, Layout::Raw);
}

#[test]
fn gpt_disallows_overlap_and_out_of_range_descriptors() {
    for (start, end, expected) in [
        (35, 40, Error::Overlap),
        (0, 34, Error::Bounds),
        (105, 104, Error::Bounds),
        (104, u64::MAX, Error::Bounds),
    ] {
        let mut b = gpt(512);
        let row = 1024 + 128;
        b[row] = 1;
        put(&mut b, row + 32, start);
        put(&mut b, row + 40, end);
        let crc = crc32fast::hash(&b[1024..1024 + 16384]);
        b[600..604].copy_from_slice(&crc.to_le_bytes());
        header_crc(&mut b[512..]);
        assert_eq!(run(&b, 512, Some(40)), Err(expected));
    }
}

#[test]
fn ebr_budget_never_returns_a_partial_chain() {
    for count in [127u32, 128, 129] {
        let mut b = vec![0; (1 + 2 * count as usize) * 512];
        entry(&mut b, 0, 15, 1, 2 * count);
        for i in 0..count {
            let table = &mut b[(1 + 2 * i as usize) * 512..];
            entry(table, 0, 7, 1, 1);
            boot(&mut table[512..], 512, 1);
            if i + 1 < count {
                entry(table, 1, 15, 2 * (i + 1), 2 * (count - i - 1));
            }
        }
        let result = run(&b, 512, None);
        if count > 128 {
            assert_eq!(result, Err(Error::Limit));
        } else {
            assert_eq!(result.unwrap().len(), count as usize);
        }
    }
}

#[test]
fn cancelled_gpt_enumeration_stops_before_the_first_volume_read() {
    use std::cell::Cell;
    let mut disk = Disk {
        data: gpt(512),
        reads: vec![],
    };
    let checks = Cell::new(0);
    let stop = || {
        checks.set(checks.get() + 1);
        checks.get() > 12
    };
    assert_eq!(
        inspect(&mut Reader::new(&mut disk, &stop).unwrap(), 512, None),
        Err(Error::Cancelled)
    );
    assert_eq!(disk.reads, [(0, 512), (512, 512), (1024, 16384)]);
}
