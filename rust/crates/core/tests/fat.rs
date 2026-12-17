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

// Companion to the 36 aligned reads in reads.rs. Exercise real FAT32
// planning and extraction, including a deleted file with a cleared chain.
#[test]
fn fat32_fault_gate_rejects_five_phases_and_three_read_failures() {
    const FAT: usize = 32 * 512;
    const HEAP: usize = FAT + 520 * 512;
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
