//! Small independent packed FAT12 volume and a source that rejects every
//! read outside its container, including under mutations.
use shihui_core::{
    Error, Reader, Result, Source,
    fat::{Catalog, Limits},
    inspect,
};
use std::cell::Cell;

struct Disk {
    bytes: Vec<u8>,
    reads: Vec<u64>,
    fail: Option<u64>,
}
impl Source for Disk {
    fn size(&self) -> u64 {
        self.bytes.len() as u64
    }
    fn read_at(&mut self, at: u64, out: &mut [u8]) -> Result<usize> {
        self.reads.push(at);
        if self.fail == Some(at) {
            return Err(Error::Media);
        }
        let start = at as usize;
        out.copy_from_slice(&self.bytes[start..start + out.len()]);
        Ok(out.len())
    }
}

fn volume() -> Disk {
    let mut bytes = vec![0; 16 * 512];
    bytes[..3].copy_from_slice(&[0xeb, 0x3c, 0x90]);
    bytes[11..24].copy_from_slice(&[0, 2, 1, 1, 0, 1, 16, 0, 16, 0, 0xf8, 1, 0]);
    bytes[510..512].copy_from_slice(&[85, 170]);
    // FAT12 entries 2 -> 5, 5 -> EOC. The tail is not physically adjacent.
    bytes[512..521].copy_from_slice(&[248, 255, 255, 5, 0, 0, 0, 240, 255]);
    let entry = &mut bytes[1024..1056];
    entry[..11].copy_from_slice(b"\xe5ILE    TXT");
    entry[11] = 32;
    entry[26] = 2;
    entry[28..30].copy_from_slice(&[3, 2]);
    bytes[1536..2048].fill(7);
    bytes[3072..3075].copy_from_slice(b"end");
    Disk {
        bytes,
        reads: vec![],
        fail: None,
    }
}

fn quick(r: &mut Reader<'_>) -> Result<Catalog> {
    let part = inspect(r, 512, Some(0))?.remove(0);
    Catalog::quick(
        r,
        part,
        Limits {
            directories: 16,
            candidates: 16,
        },
    )
}

#[test]
fn quick_to_full_reuses_root_and_preserves_file() {
    let mut disk = volume();
    let mut r = Reader::new(&mut disk, &|| false).unwrap();
    let mut catalog = quick(&mut r).unwrap();
    assert_eq!(catalog.files().len(), 1);
    assert_eq!(catalog.files()[0].path, None);
    assert_eq!(catalog.files()[0].name_str(), None);
    assert!(!catalog.traversal().orphan_searched);
    catalog.expand(&mut r).unwrap();
    assert_eq!(catalog.files().len(), 1);
    assert_eq!(catalog.expand(&mut r), Err(Error::InvalidSession));
    let mut bytes = Vec::new();
    catalog
        .extract(&mut r, 0, |b| {
            bytes.extend_from_slice(b);
            Ok(())
        })
        .unwrap();
    assert_eq!(bytes, [vec![7; 512], b"end".to_vec()].concat());
    assert_eq!(
        catalog.extract(&mut r, 1, |_| Ok(())),
        Err(Error::InvalidSelection)
    );
    assert_eq!(disk.reads.iter().filter(|&&x| x == 1024).count(), 1);
    assert_eq!(disk.reads.iter().filter(|&&x| x == 512).count(), 1);
}

#[test]
fn cancellation_output_and_media_errors_are_not_empty_successes() {
    let mut disk = volume();
    let stop = Cell::new(false);
    let cancelled = || stop.get();
    let mut r = Reader::new(&mut disk, &cancelled).unwrap();
    let mut cat = quick(&mut r).unwrap();
    assert_eq!(
        cat.extract(&mut r, 0, |_| Err(Error::Output)),
        Err(Error::Output)
    );
    stop.set(true);
    assert_eq!(cat.expand(&mut r), Err(Error::Cancelled));
    assert_eq!(cat.extract(&mut r, 0, |_| panic!()), Err(Error::Cancelled));
    disk.fail = Some(3072);
    let mut r = Reader::new(&mut disk, &|| false).unwrap();
    let mut n = 0;
    assert_eq!(
        cat.extract(&mut r, 0, |b| {
            n += b.len();
            Ok(())
        }),
        Err(Error::Media)
    );
    assert_eq!(n, 512);
    assert_eq!(r.checkpoint(), Err(Error::Media));
}

#[test]
fn empty_directory_and_bad_table() {
    let mut disk = volume();
    disk.bytes[1024] = 0;
    let mut r = Reader::new(&mut disk, &|| false).unwrap();
    let cat = quick(&mut r).unwrap();
    assert!(cat.files().is_empty() && cat.traversal().complete);
    disk.bytes[513] = 0;
    let mut r = Reader::new(&mut disk, &|| false).unwrap();
    assert!(matches!(quick(&mut r), Err(Error::InvalidTable)));
}

const FAT: usize = 32 * 512;
const HEAP: usize = FAT + 520 * 512;

fn fat32_bytes() -> Vec<u8> {
    let sectors = HEAP / 512 + 65536;
    let mut b = vec![0; sectors * 512];
    b[..3].copy_from_slice(&[0xeb, 0x58, 0x90]);
    b[11..17].copy_from_slice(&[0, 2, 1, 32, 0, 1]);
    b[21] = 0xf8;
    b[32..36].copy_from_slice(&(sectors as u32).to_le_bytes());
    b[36..40].copy_from_slice(&520u32.to_le_bytes());
    b[44] = 2;
    b[510..512].copy_from_slice(&[85, 170]);
    for (cluster, link) in [
        (0, 0xffffff8u32),
        (1, 0xfffffff),
        (2, 0xfffffff),
        (3, 5),
        (5, 0xfffffff),
    ] {
        b[FAT + 4 * cluster..FAT + 4 * cluster + 4].copy_from_slice(&link.to_le_bytes());
    }
    b
}

const CHILD: usize = HEAP + 5 * 512;

#[test]
fn fat32_deleted_short_names_are_hints_only() {
    let mut bytes = fat32_bytes();
    for (slot, (short, flags)) in [
        (b"\xe5HORT   TXT", 0),
        (b"\xe5HORT   TXT", 24),
        (b"\xe5ATA       ", 0),
        (b"\xe5       PNG", 0),
        (b"\xe5          ", 0),
        (b"\xe5A B    TXT", 0),
        (b"\xe5BC     X T", 0),
        (b"\xe5\x81BC    TXT", 0),
        (b"\xe5\x7fBC    TXT", 0),
        (b"\xe5BC     TXT", 1),
        (b"\xe5ABCDEFGXYZ", 8),
    ]
    .into_iter()
    .enumerate()
    {
        let at = HEAP + slot * 32;
        bytes[at..at + 11].copy_from_slice(short);
        bytes[at + 11] = 32;
        bytes[at + 12] = flags;
    }
    let mut disk = Disk {
        bytes,
        reads: vec![],
        fail: None,
    };
    let mut r = Reader::new(&mut disk, &|| false).unwrap();
    let cat = quick(&mut r).unwrap();
    let files = cat.files();
    assert_eq!(files.len(), 11);
    assert!(files.iter().all(|f| f.path.is_none() && f.deleted_entry));
    assert_eq!(files[0].short.as_ref(), Some(b"\xe5HORT   TXT"));
    assert_eq!(files[0].name_str(), Some("?HORT.TXT"));
    assert_eq!(files[1].name_str(), Some("?hort.txt"));
    assert_eq!(files[2].name_str(), Some("?ATA"));
    assert_eq!(files[3].name_str(), Some("?.PNG"));
    assert!(files[4..10].iter().all(|f| f.name_str().is_none()));
    assert_eq!(files[10].name_str(), Some("?abcdefg.XYZ"));
}

fn deleted_folder() -> Disk {
    let mut bytes = fat32_bytes();
    // The FAT entry for cluster 7 was cleared. Its deleted parent entry
    // still records one cluster of directory space.
    for (at, name, attr, first, size) in [
        (HEAP, b"\xe5ELETE~1   ", 16, 7, 512u32),
        (CHILD, b".          ", 16, 7, 0),
        (CHILD + 32, b"..         ", 16, 0, 0),
        (CHILD + 64, b"\xe5ILE    TXT", 32, 8, 4),
    ] {
        bytes[at..at + 11].copy_from_slice(name);
        bytes[at + 11] = attr;
        bytes[at + 26] = first;
        bytes[at + 28..at + 32].copy_from_slice(&size.to_le_bytes());
    }
    bytes[CHILD + 512..CHILD + 516].copy_from_slice(b"data");
    Disk {
        bytes,
        reads: vec![],
        fail: None,
    }
}

#[test]
fn fat32_deleted_folder_survives_quick_and_full_scan() {
    let mut disk = deleted_folder();
    let mut r = Reader::new(&mut disk, &|| false).unwrap();
    let mut cat = quick(&mut r).unwrap();
    assert!(cat.traversal().complete, "{:?}", cat.traversal());
    assert_eq!(cat.directories(), [2, 7]);
    assert_eq!(cat.files().len(), 1);
    cat.expand(&mut r).unwrap();
    assert!(cat.traversal().complete && cat.traversal().orphan_searched);
    assert_eq!(cat.files().len(), 1);
    let file = &cat.files()[0];
    assert_eq!(file.parent, 7);
    assert!(file.deleted_entry && !file.orphan && file.path.is_none());
    assert_eq!(file.name_str(), Some("?ILE.TXT"));
    let mut bytes = vec![];
    cat.extract(&mut r, 0, |chunk| {
        bytes.extend_from_slice(chunk);
        Ok(())
    })
    .unwrap();
    assert_eq!(bytes, b"data");
}

#[test]
fn fat32_residual_size_cannot_extend_a_chain_or_replace_directory_links() {
    let mut disk = deleted_folder();
    for (at, value, reason) in [
        (HEAP + 28, 1, Error::InvalidRecord), // unaligned
        (HEAP + 29, 4, Error::InvalidRecord), // no chain to a second cluster
        (HEAP + 31, 5, Error::InvalidRecord), // beyond the directory limit
        (HEAP + 20, 2, Error::Bounds),
        (CHILD, 0, Error::InvalidRecord),
        (CHILD + 11, 32, Error::InvalidRecord),
        (CHILD + 26, 6, Error::InvalidRecord),
        (CHILD + 32 + 26, 3, Error::InvalidRecord),
        (CHILD + 32 + 28, 1, Error::InvalidRecord),
    ] {
        let before = std::mem::replace(&mut disk.bytes[at], value);
        let cat = quick(&mut Reader::new(&mut disk, &|| false).unwrap()).unwrap();
        assert!(!cat.traversal().complete);
        assert_eq!(cat.traversal().issues, [(2, 0, reason)], "offset {at}");
        assert!(cat.files().is_empty());
        assert_eq!(cat.directories(), [2]);
        disk.bytes[at] = before;
    }
    // A matching non-contiguous retained chain is independent evidence.
    disk.bytes[HEAP + 28..HEAP + 32].copy_from_slice(&1024u32.to_le_bytes());
    disk.bytes[FAT + 7 * 4] = 9;
    disk.bytes[FAT + 9 * 4..FAT + 10 * 4].copy_from_slice(&0xfffffffu32.to_le_bytes());
    let cat = quick(&mut Reader::new(&mut disk, &|| false).unwrap()).unwrap();
    assert!(cat.traversal().complete);
    assert_eq!(cat.files().len(), 1);
}

#[test]
fn fat32_deleted_folder_cannot_claim_a_live_files_cluster() {
    let mut disk = deleted_folder();
    disk.bytes[FAT + 7 * 4..FAT + 8 * 4].copy_from_slice(&0xfffffffu32.to_le_bytes());
    let live = &mut disk.bytes[HEAP + 32..HEAP + 64];
    live[..11].copy_from_slice(b"LIVE    BIN");
    live[11] = 32;
    live[26] = 7;
    live[28..].copy_from_slice(&512u32.to_le_bytes());
    let cat = quick(&mut Reader::new(&mut disk, &|| false).unwrap()).unwrap();
    assert_eq!(cat.traversal().issues, [(2, 0, Error::Overlap)]);
    assert_eq!(cat.traversal().reused, 1);
    assert!(!disk.reads.contains(&(CHILD as u64)));
    assert!(cat.files().is_empty());
}

// Companion to the 36 aligned reads in reads.rs. Exercise real FAT32
// planning and extraction, including a deleted file with a cleared chain.
#[test]
fn fat32_fault_gate_rejects_five_phases_and_three_read_failures() {
    struct FaultDisk {
        data: Vec<u8>,
        at: Option<usize>,
        fault: Error,
        hits: usize,
    }
    impl Source for FaultDisk {
        fn size(&self) -> u64 {
            self.data.len() as u64
        }
        fn read_at(&mut self, at: u64, out: &mut [u8]) -> Result<usize> {
            let start = at as usize;
            if self.at == Some(start) {
                self.hits += 1;
                out.fill(0xaa);
                return match self.fault {
                    Error::ShortRead => Ok(out.len() - 1),
                    Error::Truncated => Ok(0),
                    e => Err(e),
                };
            }
            out.copy_from_slice(&self.data[start..start + out.len()]);
            Ok(out.len())
        }
    }
    let mut b = fat32_bytes();
    for (index, cluster) in [(0, 3u8), (1, 7)] {
        let at = HEAP + 32 * index;
        b[at..at + 11].copy_from_slice(b"\xe5ILE    BIN");
        b[at + 4] = b'0' + index as u8;
        b[at + 11] = 32;
        b[at + 26] = cluster;
        b[at + 28..at + 30].copy_from_slice(&515u16.to_le_bytes());
    }
    let mut d = FaultDisk {
        data: b,
        at: None,
        fault: Error::Io,
        hits: 0,
    };
    let baseline = quick(&mut Reader::new(&mut d, &|| false).unwrap()).unwrap();
    assert_eq!(baseline.files().len(), 2);
    assert_eq!(baseline.files()[0].chain.runs.len(), 2);
    assert_eq!(baseline.files()[1].chain.runs.len(), 1);
    for error in [Error::Io, Error::Truncated, Error::ShortRead] {
        for (at, file) in [
            (0, None),
            (FAT, None),
            (HEAP + 512, Some(0)),
            (HEAP + 5 * 512, Some(1)),
            (HEAP, None),
        ] {
            d.at = Some(at);
            d.fault = error;
            let hits = d.hits;
            let mut r = Reader::new(&mut d, &|| false).unwrap();
            if let Some(i) = file {
                let cat = quick(&mut r).unwrap();
                assert_eq!(
                    cat.extract(&mut r, i, |_| panic!("published failed read")),
                    Err(error)
                );
            } else {
                assert_eq!(quick(&mut r).err(), Some(error));
            }
            assert_eq!(quick(&mut r).err(), Some(error));
            assert_eq!(d.hits, hits + 1);
        }
    }
    assert_eq!(d.hits, 15);
}

#[test]
fn bounded_fat12_mutations() {
    let mut seed = 0x50_12_16_32u32;
    for _ in 0..4096 {
        let mut disk = volume();
        for base in [0, 512, 1024] {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            let index = base + (seed as usize >> 16) % if base == 0 { 64 } else { 32 };
            disk.bytes[index] ^= (seed as u8) | 1;
        }
        let mut r = Reader::new(&mut disk, &|| false).unwrap();
        if let Ok(mut cat) = quick(&mut r) {
            if cat.traversal().complete {
                cat.expand(&mut r).unwrap()
            }
            for (index, f) in cat.files().iter().enumerate() {
                let mut size = 0u64;
                cat.extract(&mut r, index, |b| {
                    size += b.len() as u64;
                    Ok(())
                })
                .unwrap();
                assert_eq!(size, f.size)
            }
        }
    }
}
