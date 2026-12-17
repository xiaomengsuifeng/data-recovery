use shihui_core::{Error, Reader, Result, Source, Window, inspect};
use std::cell::Cell;

struct Fault {
    at: u64,
    response: Result<usize>,
    reads: Vec<(u64, usize)>,
}

impl Source for Fault {
    fn size(&self) -> u64 {
        2 * 1024 * 1024 + 1
    }
    fn read_at(&mut self, at: u64, dst: &mut [u8]) -> Result<usize> {
        self.reads.push((at, dst.len()));
        assert!(at + dst.len() as u64 <= self.size());
        if (at..at + dst.len() as u64).contains(&self.at) {
            // A failed OS read can already have modified part of its buffer.
            dst[0] = 0x42;
            return self.response;
        }
        dst.fill(0);
        Ok(dst.len())
    }
}

fn healthy() -> Fault {
    Fault {
        at: u64::MAX,
        response: Ok(0),
        reads: vec![],
    }
}

#[test]
fn nested_windows_reject_before_io() {
    let mut source = healthy();
    let mut reader = Reader::new(&mut source, &|| false).unwrap();
    let area = reader.root().sectors(4, 1, 512).unwrap();
    reader.read(area, 511, &mut [0]).unwrap();
    reader.read(area, 512, &mut []).unwrap();
    for (at, len) in [(512, 1), (513, 0), (0, 513), (1, 512), (u64::MAX, 2)] {
        assert!(reader.read(area, at, &mut vec![0; len]).is_err());
    }
    assert_eq!(
        reader.read(Window::whole(u64::MAX), 0, &mut [0]),
        Err(Error::Bounds)
    );
    assert_eq!(area.sub(u64::MAX, 1), Err(Error::Overflow));
    assert_eq!(area.sectors(u64::MAX, 1, 4096), Err(Error::Overflow));
    assert_eq!(area.sectors(0, u64::MAX, 512), Err(Error::Overflow));
    assert_eq!(
        inspect(&mut reader, 1024, Some(u64::MAX)),
        Err(Error::Overflow)
    );
    for n in [0, 1, 513, 8192] {
        assert_eq!(inspect(&mut reader, n, None), Err(Error::SectorSize));
    }
    assert_eq!(source.reads, [(2559, 1)]);
}

#[test]
fn truncation_short_read_timeout_and_disconnect_are_distinct() {
    for (reply, error) in [
        (Ok(0), Error::Truncated),
        (Ok(17), Error::ShortRead),
        (Err(Error::Timeout), Error::Timeout),
        (Err(Error::Disconnected), Error::Disconnected),
    ] {
        let mut source = Fault {
            at: 1024 * 1024 + 10,
            response: reply,
            ..healthy()
        };
        let mut reader = Reader::new(&mut source, &|| false).unwrap();
        assert_eq!(reader.sha256(|_, _| Ok(())), Err(error));
        assert_eq!(source.reads, [(0, 1048576), (1048576, 1048576)]);
    }
}

#[test]
fn cancelled_before_and_between_blocks() {
    let mut source = healthy();
    let stop = Cell::new(true);
    let check = || stop.get();
    let mut r = Reader::new(&mut source, &check).unwrap();
    assert_eq!(inspect(&mut r, 512, None), Err(Error::Cancelled));
    stop.set(false);
    assert_eq!(
        r.sha256(|_, _| {
            stop.set(true);
            Ok(())
        }),
        Err(Error::Cancelled)
    );
    assert_eq!(source.reads, [(0, 1048576)]);
}

#[test]
fn legacy_read_fault_matrix_never_publishes_partial_bytes_or_reuses_source() {
    // Same lengths, offset and fault types as tools/native/test_fat32_io.cpp.
    let mut count = 0;
    for sector in [512, 4096] {
        for len in [4usize, 32, 144, 512, 4096, 65537] {
            for (reply, error) in [
                (Err(Error::Io), Error::Io),
                (Ok(0), Error::Truncated),
                (Ok(len - 1), Error::ShortRead),
            ] {
                let mut source = Fault {
                    at: 17,
                    response: reply,
                    ..healthy()
                };
                let mut reader = Reader::new(&mut source, &|| false).unwrap();
                let volume = reader
                    .root()
                    .sectors(0, 1048576 / sector as u64, sector)
                    .unwrap();
                let mut buf = vec![b'X'; len];
                assert_eq!(reader.read(volume, 17, &mut buf), Err(error));
                assert!(buf.iter().all(|b| *b == b'X'));
                assert_eq!(reader.read(volume, 0, &mut [0]), Err(error));
                assert_eq!(source.reads, [(17, len)]);
                count += 1;
            }
        }
    }
    assert_eq!(count, 36);
}

#[test]
fn cancellation_during_io_hides_the_result_and_stops_the_next_read() {
    let calls = Cell::new(0);
    let cancelled = || {
        calls.set(calls.get() + 1);
        calls.get() >= 2
    };
    let mut source = healthy();
    let mut reader = Reader::new(&mut source, &cancelled).unwrap();
    let mut bytes = [7; 512];
    for _ in 0..2 {
        assert_eq!(
            reader.read(reader.root(), 0, &mut bytes),
            Err(Error::Cancelled)
        );
        assert_eq!(bytes, [7; 512]);
    }
    assert_eq!(source.reads, [(0, 512)]);
}

#[test]
fn sector_conversion_matches_wider_arithmetic() {
    let mut seed = 0x5241_5731_4453_0001u64;
    let mut next = || {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        seed
    };
    for sector in [512, 1024, 2048, 4096] {
        let limit = u64::MAX / u64::from(sector);
        for i in 0..4096 {
            let lba = if i % 4 == 0 {
                next()
            } else {
                next() % (limit + 1)
            };
            let count = if i % 4 == 1 {
                next()
            } else {
                next() % (limit + 1)
            };
            let size = next();
            let fits = (lba as u128 + count as u128) * sector as u128 <= size as u128;
            let area = Window::whole(size).sectors(lba, count, sector);
            assert_eq!(area.is_ok(), fits, "{sector} {size} {lba} {count}");
            if let Ok(area) = area {
                assert_eq!(area.start(), lba * u64::from(sector));
                assert_eq!(area.length(), count * u64::from(sector));
            }
        }
    }
}
