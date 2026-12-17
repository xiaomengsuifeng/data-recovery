use super::{entropy::Decoder, markers::parse, *};
use crate::{
    Error, Reader, Source, Window,
    allocation::{Allocation, bitmap_capacity},
};
use std::cell::Cell;

fn segment(dst: &mut Vec<u8>, tag: u8, data: &[u8]) {
    dst.extend([255, tag]);
    dst.extend(u16::try_from(data.len() + 2).unwrap().to_be_bytes());
    dst.extend(data);
}

#[test]
fn overlapping_soi_in_one_block_and_across_blocks() {
    let bytes = image();
    for offset in [0, (1 << 20) - 3, (1 << 20) - 2] {
        let mut f = Fixture::new(2 << 20);
        f.put(offset, &[255, 216]);
        f.put(offset + 2, &bytes);
        let result = f.run(7, false, 5).unwrap();
        assert_eq!(result.signature_checks, 2);
        assert_eq!(result.candidates.len(), 1);
        assert_eq!(result.candidates[0].extents[0][0], offset as u64 + 2);
    }
}

#[test]
fn split_metadata_checks_offsets_thumbnails_profiles_and_xml() {
    let thumb = image();
    let mut exif = b"Exif\0\0II*\0\x08\0\0\0\x02\0".to_vec();
    for (tag, value) in [(0x201u16, 38u32), (0x202, thumb.len() as u32)] {
        exif.extend(tag.to_le_bytes());
        exif.extend([4, 0, 1, 0, 0, 0]);
        exif.extend(value.to_le_bytes());
    }
    exif.extend([0; 4]);
    exif.extend(&thumb);
    let joined = |tag, payload: &[u8]| {
        let mut data = vec![255, 216, 255, 255];
        segment(&mut data, tag, payload);
        data.extend(&thumb[2..]);
        let n = data.len() as u64;
        for point in [3, 6, 9, 7 + payload.len() as u64] {
            let result = metadata::validate(&data, &[[0, point], [4096, n - point]], &|| false);
            if result != Ok(true) {
                return result;
            }
        }
        Ok(true)
    };
    assert_eq!(joined(225, &exif), Ok(true));
    for n in 1..=4 {
        let mut padded = exif.clone();
        padded[36..40].copy_from_slice(&((thumb.len() + n) as u32).to_le_bytes());
        padded.resize(exif.len() + n, 0);
        let mut xml = b"http://ns.adobe.com/xap/1.0/\0<x/>".to_vec();
        xml.resize(xml.len() + n, 0);
        assert_eq!(joined(225, &padded).is_ok(), n <= 3);
        assert_eq!(joined(225, &xml).is_ok(), n <= 3);
        *padded.last_mut().unwrap() = 1;
        assert!(joined(225, &padded).is_err());
    }
    assert!(joined(225, b"http://ns.adobe.com/xap/1.0/\0<x\0/>").is_err());
    for i in [10, 16, 24, 36, 44, exif.len() - 1] {
        let mut bad = exif.clone();
        bad[i] ^= 255;
        assert!(joined(225, &bad).is_err(), "{i}");
    }
    assert!(joined(225, &exif[..exif.len() - 1]).is_err());
    let mut profile = vec![0; 152];
    profile[..4].copy_from_slice(&152u32.to_be_bytes());
    profile[36..40].copy_from_slice(b"acsp");
    profile[128..132].copy_from_slice(&1u32.to_be_bytes());
    profile[132..136].copy_from_slice(b"desc");
    profile[136..140].copy_from_slice(&144u32.to_be_bytes());
    profile[140..144].copy_from_slice(&8u32.to_be_bytes());
    let icc = |v: &[u8]| joined(226, &[&b"ICC_PROFILE\0\x01\x01"[..], v].concat());
    assert_eq!(icc(&profile), Ok(true));
    for i in [1, 36, 128, 137, 143] {
        let mut bad = profile.clone();
        bad[i] ^= 255;
        assert!(icc(&bad).is_err());
    }
    assert_eq!(joined(225, b"http://ns.adobe.com/xap/1.0/\0<x/>"), Ok(true));
    assert!(joined(225, b"http://ns.adobe.com/xap/1.0/\0<x>").is_err());
    assert!(joined(225, b"http://ns.adobe.com/xap/1.0/\0<x>\xff</x>").is_err());
}

#[test]
fn layout_budget_charges_examined_bytes_and_stops_on_unresolved_suffix() {
    let mut decoder = FragmentDecoder::new();
    let mut budget = 64 << 20;
    let mut bad = vec![0; 7 << 20];
    bad[..2].copy_from_slice(&[255, 216]);
    for _ in 0..128 {
        assert_eq!(decoder.bounded(&bad, &mut budget, &|| false), Ok(None));
    }
    assert_eq!(budget, (64 << 20) - 3 * 128);
    let bytes = image();
    let mut short = bytes.len() as u64 - 1;
    assert_eq!(
        decoder.bounded(&bytes, &mut short, &|| false),
        Err(Error::JpegBudget)
    );
    let mut exactly = bytes.len() as u64;
    assert!(
        decoder
            .bounded(&bytes, &mut exactly, &|| false)
            .unwrap()
            .is_some()
    );
    assert_eq!(exactly, 0);
    assert_eq!(
        decoder.bounded(&bytes, &mut budget, &|| true),
        Err(Error::Cancelled)
    );
}

#[test]
fn long_fill_stuffing_restart_and_segment_cap() {
    let data = image();
    for n in [
        0,
        1,
        CHECK_BYTES - 1,
        CHECK_BYTES,
        CHECK_BYTES + 1,
        2 * CHECK_BYTES,
    ] {
        let bytes = [vec![255, 216], vec![255; n], data[2..].to_vec()].concat();
        assert_eq!(inspect(&bytes, false, &|| false).unwrap().size, bytes.len());
        let restart = [
            header(2, 0, 1),
            vec![63],
            vec![255; n],
            vec![255, 208, 63, 255, 217],
        ]
        .concat();
        assert_eq!(
            inspect(&restart, true, &|| false).unwrap().size,
            restart.len()
        );
    }
    for code in [0, 208, 215] {
        let bytes = [
            header(2, 0, 0),
            [255, code].repeat(2 * CHECK_BYTES),
            vec![255, 217],
        ]
        .concat();
        let checks = Cell::new(0);
        let stop = || {
            checks.set(checks.get() + 1);
            checks.get() >= 8
        };
        assert_eq!(inspect(&bytes, true, &stop), Err(Reject::Cancelled));
        assert!(matches!(
            inspect(&bytes, true, &|| false),
            Err(Reject::Restart | Reject::Huffman)
        ));
    }
    let mut excess = vec![255, 216];
    excess.extend([255, 254, 0, 2].repeat(100001));
    excess.extend(&data[2..]);
    assert_eq!(inspect(&excess, false, &|| false), Err(Reject::Marker));
}

#[test]
fn non_interleaved_scans_and_alternate_selector_context() {
    let mut base = header(8, 0, 0);
    let pos = marker(&base, 0xc0);
    let tables = base[marker(&base, 0xc4)..marker(&base, 0xda)].to_vec();
    base.truncate(pos);
    segment(
        &mut base,
        0xc0,
        &[8, 0, 8, 0, 64, 3, 1, 0x21, 0, 2, 0x11, 0, 3, 0x11, 0],
    );
    base.extend(&tables);
    let mut alt = tables.clone();
    alt[4] = 1;
    alt[22] = 0x11;
    base.extend(alt);
    let scans = |choice| {
        let mut bytes = base.clone();
        for channel in 1..=3 {
            segment(&mut bytes, 0xda, &[1, channel, choice, 0, 63, 0]);
            bytes.push(0);
            if channel == 1 {
                bytes.push(0);
            }
        }
        bytes.extend([255, 217]);
        bytes
    };
    for mask in 0..8 {
        let mut decoder = Decoder::new(mask);
        for choice in [0, 0x11] {
            let bytes = scans(choice);
            assert!(parse(&bytes, true, &mut decoder, &|| false).is_ok());
        }
        assert_eq!((decoder.calls, decoder.hits, decoder.resumes), (6, 0, 0));
    }
}

#[test]
fn longest_codes_and_seeded_mutations_match_plain_decoder() {
    let mut bytes = header(2, 0, 0);
    let dht = marker(&bytes, 0xc4);
    bytes[dht + 5] = 0;
    bytes[dht + 20] = 1;
    bytes[dht + 23] = 0;
    bytes[dht + 38] = 1;
    bytes.extend([0; 8]);
    bytes.extend([255, 217]);
    assert!(inspect(&bytes, true, &|| false).is_ok());
    let mut state = 20260921u32;
    let mut decoders: Vec<_> = (0..8).map(Decoder::new).collect();
    for i in 0..1024 {
        let mut sample = bytes.clone();
        for _ in 0..=i % 4 {
            state = state.wrapping_mul(1664525).wrapping_add(1013904223);
            let index = state as usize % sample.len();
            sample[index] ^= (state >> 24) as u8;
        }
        let expected = inspect(&sample, true, &|| false);
        for decoder in &mut decoders {
            assert_eq!(parse(&sample, true, decoder, &|| false), expected);
        }
    }
}

#[test]
fn changed_data_reallocation_overlap_and_extent_overflow_stop_before_export() {
    let data = image();
    let mut f = Fixture::new(4096);
    f.put(0, &data);
    let mut c = f.run(7, false, 1).unwrap().candidates.pop().unwrap();
    f.data[7] = 2;
    assert_eq!(f.verify(&c), Err(Error::SourceChanged));
    f.data[7] = 1;
    f.bits[0] |= 1;
    assert_eq!(f.verify(&c), Err(Error::SourceChanged));
    f.bits[0] &= !1;
    assert_eq!(f.verify(&c).unwrap(), data);
    c.extents = vec![[0, 64], [63, data.len() as u64 - 64]];
    assert_eq!(f.verify(&c), Err(Error::InvalidRecord));
    c.extents = vec![[u64::MAX, 2]];
    assert_eq!(f.verify(&c), Err(Error::Overflow));
    c.extents = vec![[0, 1]];
    assert_eq!(f.verify(&c), Err(Error::InvalidRecord));
    c.extents = vec![[0, 1]; 33];
    assert_eq!(f.verify(&c), Err(Error::InvalidRecord));
}

#[test]
fn bitmap_rounding_clipping_truncation_and_cluster_order() {
    assert_eq!(bitmap_capacity(0), Err(Error::InvalidVolume));
    assert_eq!(bitmap_capacity(1 << 29), Ok(64 << 20));
    assert_eq!(bitmap_capacity((1 << 29) + 1), Err(Error::Limit));
    let area = Window::whole(1 << 20).sub(1536, 9 * 512).unwrap();
    for n in [0, 1, 9] {
        assert!(Allocation::new(area, 512, vec![0; n]).is_err());
    }
    for n in [0, 511, 1023, 2048] {
        assert!(Allocation::new(area, n, vec![0; 8]).is_err());
    }
    for value in 0..=255 {
        let map = Allocation::new(area, 512, vec![value, 0]).unwrap();
        for start in [0, 1536, 1600, 2048, 5757, 9000] {
            let ranges = map
                .free_runs(start..6000, &|| false)
                .collect::<crate::Result<Vec<_>>>()
                .unwrap();
            for at in [
                0, 1536, 1599, 1600, 2047, 2048, 2559, 3072, 4096, 5120, 5757, 5999, 6000,
            ] {
                let expected = at >= start
                    && (1536..6000).contains(&at)
                    && ((value as u64) & (1 << ((at - 1536) / 512)) == 0);
                assert_eq!(ranges.iter().any(|r| r.contains(&at)), expected);
            }
        }
    }
}

#[test]
fn stop_short_read_and_limits_never_become_empty_success() {
    struct Broken;
    impl Source for Broken {
        fn size(&self) -> u64 {
            4096
        }
        fn read_at(&mut self, _: u64, bytes: &mut [u8]) -> crate::Result<usize> {
            Ok(bytes.len() - 1)
        }
    }
    let map = Allocation::new(Window::whole(4096), 512, vec![0]).unwrap();
    let mut f = Fixture::new(1 << 20);
    f.put(0, &[255, 216, 255, 0].repeat(1024));
    for mask in 0..8 {
        let mut broken = Broken;
        let mut r = Reader::new(&mut broken, &|| false).unwrap();
        assert_eq!(
            search(&mut r, &map, true, 2, mask).unwrap_err(),
            Error::ShortRead
        );
        let mut r = Reader::new(&mut f, &|| true).unwrap();
        assert_eq!(
            search(&mut r, &map, true, 2, mask).unwrap_err(),
            Error::Cancelled
        );
    }
    f.bits.fill(0);
    for mask in 0..8 {
        assert_eq!(f.run(mask, false, 5).unwrap_err(), Error::JpegBudget);
    }
    assert_eq!(f.run(8, false, 1).unwrap_err(), Error::Bounds);
    assert_eq!(f.run(7, false, 0).unwrap_err(), Error::Limit);
    let mut flood = Fixture::new(16 << 20);
    let block = [255, 216, 255, 0].repeat(128);
    for n in 0..800 {
        flood.put(n * 1024, &block);
    }
    for mask in 0..8 {
        assert_eq!(
            flood.run(mask, false, 5).unwrap_err(),
            Error::JpegSignatures
        );
    }
}

#[test]
fn tail_count_cap_and_cancellation_mid_reconstruction() {
    let mut f = Fixture::new(2 << 20);
    let mut start = header(2, 0, 0);
    start.extend([0, 255, 217]); // invalid padding even in a longer suffix
    f.put(0, &start);
    f.bits.fill(0);
    let r = f.compare(&[], true);
    assert_eq!(
        (
            r.max_heads_tried,
            r.tail_starts,
            r.tail_limit,
            r.budget_limit
        ),
        (8, 128, 1, 0)
    );
    let map = f.map();
    for mask in 0..8 {
        let checks = Cell::new(0);
        let stop = || {
            checks.set(checks.get() + 1);
            checks.get() >= 200
        };
        let mut reader = Reader::new(&mut f, &stop).unwrap();
        assert_eq!(
            search(&mut reader, &map, true, 1, mask).unwrap_err(),
            Error::Cancelled
        );
    }
}

struct Fixture {
    data: Vec<u8>,
    len: usize,
    bits: Vec<u8>,
}

impl Source for Fixture {
    fn size(&self) -> u64 {
        self.len as u64
    }
    fn read_at(&mut self, offset: u64, dst: &mut [u8]) -> crate::Result<usize> {
        let at = offset as usize;
        let n = dst.len().min(self.data.len().saturating_sub(at));
        if n > 0 {
            dst[..n].copy_from_slice(&self.data[at..at + n]);
        }
        dst[n..].fill(0);
        Ok(dst.len())
    }
}

impl Fixture {
    fn new(len: usize) -> Self {
        Self {
            data: Vec::new(),
            len,
            bits: vec![255; len.div_ceil(4096)],
        }
    }
    fn put(&mut self, at: usize, data: &[u8]) {
        let end = at + data.len();
        assert!(end <= self.len);
        self.data.resize(self.data.len().max(end), 0);
        self.data[at..end].copy_from_slice(data);
        for i in at / 512..end.div_ceil(512) {
            self.bits[i / 8] &= !(1 << (i % 8));
        }
    }
    fn map(&self) -> Allocation {
        Allocation::new(Window::whole(self.size()), 512, self.bits.clone()).unwrap()
    }
    fn run(&mut self, mask: u8, fragments: bool, limit: u64) -> crate::Result<Report> {
        let map = self.map();
        search(
            &mut Reader::new(self, &|| false)?,
            &map,
            fragments,
            limit,
            mask,
        )
    }
    fn verify(&mut self, c: &Candidate) -> crate::Result<Vec<u8>> {
        let map = self.map();
        extract(&mut Reader::new(self, &|| false)?, &map, c)
    }

    fn compare(&mut self, expected: &[&[u8]], fragments: bool) -> Report {
        let plain = self.run(0, fragments, 10).unwrap();
        for mask in 0..8 {
            let r = self.run(mask, fragments, 10).unwrap();
            assert_eq!(r.candidates.len(), expected.len(), "mask={mask}");
            for ((c, base), bytes) in r.candidates.iter().zip(&plain.candidates).zip(expected) {
                assert_eq!((&c.info, &c.extents), (&base.info, &base.extents));
                assert_eq!(self.verify(c).unwrap(), *bytes);
            }
            assert_eq!(
                (
                    r.signature_checks,
                    r.signature_bytes,
                    r.budget_left,
                    r.ambiguous_headers,
                    r.budget_limit,
                    r.tail_limit,
                    r.entropy_calls
                ),
                (
                    plain.signature_checks,
                    plain.signature_bytes,
                    plain.budget_left,
                    plain.ambiguous_headers,
                    plain.budget_limit,
                    plain.tail_limit,
                    plain.entropy_calls
                )
            );
            for (a, b) in [
                (&r.contiguous, &plain.contiguous),
                (&r.ordered, &plain.ordered),
                (&r.pairs, &plain.pairs),
            ] {
                assert_eq!(
                    (a.attempts, a.valid, &a.rejected),
                    (b.attempts, b.valid, &b.rejected)
                );
            }
        }
        plain
    }
}

#[test]
fn block_splits_last_byte_nested_signatures_and_allocated_gaps() {
    let data = image();
    for split in 1..=2 {
        let mut f = Fixture::new(2 << 20);
        f.bits.fill(0);
        f.put((1 << 20) - split, &data);
        f.put(f.len - data.len(), &data);
        let r = f.compare(&[&data, &data], false);
        assert_eq!(r.signature_bytes, f.size());
        assert_eq!(r.signature_checks, 2);
    }
    let mut outer = vec![255, 216];
    segment(&mut outer, 0xe1, &data);
    outer.extend(&data[2..]);
    let mut f = Fixture::new(4096);
    f.put(0, &outer);
    f.put(1022, &data[..2]);
    f.put(1536, &data[2..]);
    f.put(2560, &data);
    f.bits[0] |= 1 << 5;
    let r = f.compare(&[&outer, &data], false);
    assert_eq!(r.signature_checks, 2);
    assert_eq!(r.signature_bytes, 1536);
    assert_eq!(f.run(7, false, 1).unwrap_err(), Error::Limit);
    f.bits.fill(255);
    assert_eq!(f.compare(&[], true).signature_bytes, 0);
    f.bits.fill(0);
    f.data.clear();
    assert_eq!(f.compare(&[], true).signature_checks, 0);
}

#[test]
fn two_valid_different_tails_are_ambiguous_identical_tails_keep_physical_order() {
    let head = padded(&header(2, 1, 0), 512);
    let first = [3, 255, 217];
    let second = [0x4b, 255, 217];
    let mut f = Fixture::new(4096);
    f.put(512, &head);
    f.put(1536, &first);
    f.put(2560, &second);
    f.compare(&[], false);
    assert_eq!(f.compare(&[], true).ambiguous_headers, 1);
    f.put(2560, &first);
    let r = f.compare(&[&[head, first.to_vec()].concat()], true);
    assert_eq!(r.ambiguous_headers, 0);
    assert_eq!(r.candidates[0].extents, [[512, 512], [2560, 3]]);
    f.put(1536, &[0, 255, 217]);
    f.put(2560, &[0xff, 0xd9, 3]);
    let r = f.compare(&[], true);
    assert_eq!(r.pairs.rejected.get(&Reject::Padding), Some(&1));
}

fn guided(
    fixture: &mut Fixture,
    start: u64,
    size: u64,
    cleared: bool,
) -> (Vec<crate::carve::Found>, Vec<Option<bool>>) {
    use crate::{
        carve::{Index, Kind, Settings},
        fat::DeletedLength,
    };
    let map = fixture.map();
    let mut index = Index::default();
    if size > 0 {
        index.set_deleted_lengths(
            [(
                start,
                DeletedLength {
                    bytes: size,
                    cleared,
                    path: Some("/photo.jpg".to_owned()),
                },
            )]
            .into(),
        );
    }
    let settings = Settings {
        formats: &[Kind::Jpeg],
        reassemble: true,
        threads: 1,
        limit: 1,
    };
    index
        .scan(
            &mut Reader::new(fixture, &|| false).unwrap(),
            &map,
            settings.formats,
            |_| Ok(()),
        )
        .unwrap();
    let report = index.validate(fixture, &map, &settings, &|| false).unwrap();
    let paths = report
        .candidates
        .iter()
        .map(|f| {
            index
                .directory_hint(&map, f, &|| false)
                .unwrap()
                .map(|(_, ordered)| ordered)
        })
        .collect::<Vec<_>>();
    (report.candidates, paths)
}

#[test]
fn guided_reverse_above_four_gib_and_mixed_app_payloads() {
    use crate::carve::{Index, Kind, Settings};
    use crate::fat::DeletedLength;
    const BASE: u64 = (1 << 32) + 512;
    struct High(Fixture);
    impl Source for High {
        fn size(&self) -> u64 {
            BASE + self.0.size()
        }
        fn read_at(&mut self, offset: u64, data: &mut [u8]) -> crate::Result<usize> {
            self.0
                .read_at(offset.checked_sub(BASE).ok_or(Error::Bounds)?, data)
        }
    }
    let mut data = vec![255, 216];
    let mut xmp = vec![b' '; 4090];
    for (i, b) in xmp.iter_mut().enumerate() {
        *b = 32 + ((i * i + 13 * i) % 89) as u8;
    }
    segment(&mut data, 0xe1, &xmp);
    // APP data can end an embedded thumbnail, contain whole blank
    // clusters, and continue with binary data before the next DQT.
    let mut icc = vec![177; 1532 - 69];
    icc[480..482].copy_from_slice(&[255, 217]);
    icc[482..1020].fill(0);
    icc[1101..1103].copy_from_slice(&[255, 85]);
    segment(&mut data, 0xe2, &icc);
    data.extend_from_slice(&image()[2..]);
    let mut source = High(Fixture::new(32768));
    let mut physical = vec![0; 32768];
    physical[16384..20480].copy_from_slice(&data[..4096]);
    physical[8192..9728].copy_from_slice(&data[4096..5632]);
    physical[..data.len() - 5632].copy_from_slice(&data[5632..]);
    source.0.put(0, &physical);
    let map = Allocation::new(
        Window::whole(source.size()).sub(BASE, 32768).unwrap(),
        512,
        source.0.bits.clone(),
    )
    .unwrap();
    let mut index = Index::default();
    index.set_deleted_lengths(
        [(
            BASE + 16384,
            DeletedLength {
                bytes: data.len() as u64,
                cleared: true,
                path: None,
            },
        )]
        .into(),
    );
    let options = Settings {
        formats: &[Kind::Jpeg],
        reassemble: true,
        threads: 1,
        limit: 8,
    };
    index
        .scan(
            &mut Reader::new(&mut source, &|| false).unwrap(),
            &map,
            options.formats,
            |_| Ok(()),
        )
        .unwrap();
    let result = index
        .validate(&mut source, &map, &options, &|| false)
        .unwrap();
    assert_eq!(result.candidates.len(), 1);
    assert_eq!(
        result.candidates[0].sha256,
        inspect(&data, false, &|| false).unwrap().sha256
    );
    assert_eq!(
        result.candidates[0].extents,
        [
            [BASE + 16384, 4096],
            [BASE + 8192, 1536],
            [BASE, (data.len() - 5632) as u64]
        ]
    );
}

#[test]
fn jpeg_cache_charges_only_source_bytes_and_rejects_impossible_headers() {
    let mut source = Fixture::new(1 << 20);
    source.put(0, &[255, 216, 255, 192, 0, 1]);
    source.put(512, &[165; 512]);
    let map = source.map();
    let mut reader = Reader::new(&mut source, &|| false).unwrap();
    let mut cache = ReadCache::default();
    let mut left = 1024;
    let mut block = [0; 512];
    cache.read(&mut reader, 256, &mut block, &mut left).unwrap();
    cache.read(&mut reader, 512, &mut block, &mut left).unwrap();
    assert_eq!(block, [165; 512]);
    assert_eq!(left, 256);
    let (hit, stats, spent) =
        probe(&mut reader, &map, 0..1024, true, left, None, &mut cache).unwrap();
    assert!(hit.is_none() && stats.invalid_prefix);
    assert_eq!((spent, stats.budget_left, stats.tail_starts), (256, 0, 0));
    assert_eq!(
        cache.read(&mut reader, 1024, &mut block, &mut 0),
        Err(Error::JpegBudget)
    );
}

#[test]
fn exfat_length_guides_long_heads_without_guessing_ambiguous_tails() {
    let run = guided;
    let mut f = Fixture::new(1 << 18);
    let head = padded(&header(2, 1, 0), 9 * 512);
    let size = head.len() as u64 + 3;
    let start = 200 * 512;
    f.put(start, &head);
    f.put(512, &[3, 255, 217]);
    assert!(run(&mut f, start as u64, size, false).0.is_empty());
    assert!(run(&mut f, start as u64, size + 1, true).0.is_empty());
    let (hits, paths) = run(&mut f, start as u64, size, true);
    assert_eq!(hits[0].extents, [[start as u64, size - 3], [512, 3]]);
    assert_eq!(paths, [Some(false)]);
    f.put(3 * 512, &[0x4b, 255, 217]);
    assert!(run(&mut f, start as u64, size, true).0.is_empty());
    f.bits[0] = 255;
    assert!(run(&mut f, start as u64, size, true).0.is_empty());
    f.put(start + head.len() + 2 * 512, &[3, 255, 217]);
    assert_eq!(run(&mut f, start as u64, size, true).1, [Some(true)]);
    assert!(run(&mut f, start as u64, size + 1, true).0.is_empty());
}

#[test]
fn exfat_cluster_cuts_after_32_reverse_multi_and_one_byte_eoi() {
    let mut data = padded(&image(), 150 * 512 + 1);
    // Use nonzero APP payloads. Each extent can be distinguished by content.
    let mut at = 2;
    while data[at + 1] == 0xe1 {
        let len = u16::from_be_bytes([data[at + 2], data[at + 3]]) as usize;
        for (i, b) in data[at + 4..at + 2 + len].iter_mut().enumerate() {
            *b = 128 + ((at + i) / 512 % 120) as u8;
        }
        at += 2 + len;
    }
    let size = data.len() as u64;
    for lengths in [
        vec![33, 118],
        vec![75, 76],
        vec![150, 1],
        vec![47, 55, 49],
        vec![47, 55, 45, 4],
        vec![47, 55, 27, 22],
    ] {
        let mut f = Fixture::new(512 * 600);
        let mut cursor = 0;
        let mut extents = vec![];
        for (i, n) in lengths.iter().enumerate() {
            let a = [330, 15, 195, 110][i] * 512;
            let end = (cursor + n * 512).min(data.len());
            f.put(a, &data[cursor..end]);
            extents.push([a as u64, (end - cursor) as u64]);
            cursor = end;
        }
        let (hits, paths) = guided(&mut f, extents[0][0], size, true);
        if lengths == [47, 55, 27, 22] {
            // Swapping two runs wholly inside one APP payload preserves
            // every marker and entropy bit. Neither order can be trusted.
            let mut swapped = data.clone();
            swapped[47 * 512..129 * 512].rotate_left(55 * 512);
            assert_ne!(
                inspect_fragment(&swapped, &|| false).0.unwrap().sha256,
                inspect_fragment(&data, &|| false).0.unwrap().sha256
            );
            assert!(hits.is_empty());
            continue;
        }
        assert_eq!(hits.len(), 1, "{lengths:?}");
        assert_eq!(hits[0].extents, extents);
        assert_eq!(hits[0].sha256, digest(&data, &|| false).unwrap());
        assert_eq!(paths, [Some(false)]);
        let missing = (extents[1][0] / 512) as usize;
        f.bits[missing / 8] |= 1 << (missing % 8);
        assert!(guided(&mut f, extents[0][0], size, true).0.is_empty());
    }
}

#[test]
fn ordered_directory_paths_require_every_intervening_free_run() {
    use crate::{
        carve::{Found, Index, Kind},
        fat::DeletedLength,
    };
    let mut fixture = Fixture::new(16 * 512);
    // Single free clusters at 1, 4, 7 and 10. The final JPEG cluster is short.
    fixture.bits.fill(255);
    for i in [1, 4, 7, 10] {
        fixture.bits[i / 8] &= !(1 << (i % 8));
    }
    let hint = |f: &Fixture, positions: &[u64], conflict: bool| {
        let size = 512 * (positions.len() as u64 - 1) + 39;
        let entry = || DeletedLength {
            bytes: size,
            cleared: true,
            path: Some("/photo.jpg".to_owned()),
        };
        let mut index = Index::default();
        let mut entries = std::collections::BTreeMap::from([(positions[0] * 512, entry())]);
        if conflict {
            entries.insert(4 * 512, entry());
        }
        index.set_deleted_lengths(entries);
        let mut extents: Vec<_> = positions.iter().map(|&p| [p * 512, 512]).collect();
        extents.last_mut().unwrap()[1] = 39;
        let found = Found {
            kind: Kind::Jpeg,
            size,
            sha256: String::new(),
            extents,
            validation: "test",
            dimensions: None,
        };
        index
            .directory_hint(&f.map(), &found, &|| false)
            .unwrap()
            .unwrap()
            .1
    };
    assert!(hint(&fixture, &[1, 4, 7], false));
    assert!(hint(&fixture, &[1, 4, 7, 10], false));
    assert!(!hint(&fixture, &[1, 4, 7, 10], true));
    assert!(!hint(&fixture, &[1, 7, 10], false));
    assert!(!hint(&fixture, &[10, 7, 4, 1], false));
    assert!(!hint(&fixture, &[1, 4, 4, 7], false));
    fixture.bits[0] &= !(1 << 2);
    assert!(!hint(&fixture, &[1, 4, 7], false));
    fixture.bits[0] |= (1 << 2) | (1 << 4);
    assert!(!hint(&fixture, &[1, 4, 7], false));
}

#[test]
fn only_syntactically_valid_join_reuses_physical_bytes_and_must_be_rejected() {
    let mut data = vec![255, 216];
    segment(&mut data, 0xe1, &[0; 2042]);
    data.extend(&image()[2..]);
    assert!(inspect(&data, true, &|| false).is_ok());
    let mut f = Fixture::new(4096);
    f.put(0, &data[..1536]);
    f.put(1536, &data[2048..]);
    let r = f.compare(&[], true);
    assert!(r.overlap_rejections > 0);
    assert_eq!(r.pairs.valid, r.overlap_rejections);
}

#[test]
fn boundary_windows_in_both_directions_and_ordered_extents() {
    let head = 16 << 20;
    let prefix = padded(&header(2, 0, 0), 512);
    let original = [prefix.clone(), vec![15, 255, 217]].concat();
    let radius = 4 << 20;
    for (tail, ordered, pair) in [
        (head - radius - 512, false, false),
        (head - radius, false, true),
        (head - 1024, false, true),
        (head + radius - 512, true, true),
        (head + radius, true, false),
        (head + (32 << 20), true, false),
        (head + (32 << 20) + 512, false, false),
    ] {
        let mut f = Fixture::new(64 << 20);
        f.put(head, &prefix);
        f.put(tail, &original[512..]);
        let expected: Vec<&[u8]> = if ordered || pair {
            vec![&original]
        } else {
            vec![]
        };
        let r = f.compare(&expected, true);
        assert_eq!(r.ordered.valid, u64::from(ordered));
        assert_eq!(r.pairs.valid, u64::from(pair));
    }
    let data = padded(&image(), 1800);
    let mut f = Fixture::new(8192);
    f.put(512, &data[..512]);
    f.put(1536, &data[512..1024]);
    f.put(2560, &data[1024..]);
    assert_eq!(f.compare(&[&data], true).candidates[0].extents.len(), 3);
    f.put(1536, &data[1024..1536]);
    f.put(2560, &data[512..1024]);
    f.compare(&[], true);
}

#[test]
fn eight_mib_boundary_and_suffix_past_search_radius() {
    for size in [REASSEMBLY_BYTES - 1, REASSEMBLY_BYTES, REASSEMBLY_BYTES + 1] {
        let data = padded(&image(), size);
        let mut f = Fixture::new(64 << 20);
        f.put(0, &data[..512]);
        f.put(512, &[0; 9 * 512]);
        let tail = (4 << 20) - 512;
        f.put(tail, &data[512..]);
        let expected: Vec<&[u8]> = if size > REASSEMBLY_BYTES {
            vec![]
        } else {
            vec![&data]
        };
        let r = f.compare(&expected, true);
        assert_eq!(r.max_heads_tried, 8);
        assert_eq!(r.ordered.valid, 0);
        if let Some(c) = r.candidates.first() {
            assert_eq!(c.extents, [[0, 512], [tail as u64, (size - 512) as u64]]);
        }
    }
}

// One-bit Huffman codes for DC and EOB. DC category 1 admits two different
// coefficients with otherwise identical tables and sampling.
fn header(blocks: u16, dc: u8, interval: u16) -> Vec<u8> {
    let mut bytes = vec![255, 216];
    let mut quant = [1; 65];
    quant[0] = 0;
    segment(&mut bytes, 0xdb, &quant);
    let [hi, lo] = (8 * blocks).to_be_bytes();
    segment(&mut bytes, 0xc0, &[8, 0, 8, hi, lo, 1, 1, 0x11, 0]);
    let mut table = [0; 36];
    table[1] = 1;
    table[17] = dc;
    table[18] = 0x10;
    table[19] = 1;
    segment(&mut bytes, 0xc4, &table);
    if interval > 0 {
        segment(&mut bytes, 0xdd, &interval.to_be_bytes());
    }
    segment(&mut bytes, 0xda, &[1, 1, 0, 0, 63, 0]);
    bytes
}

fn image() -> Vec<u8> {
    [header(2, 0, 0), vec![15, 255, 217]].concat()
}

fn marker(data: &[u8], tag: u8) -> usize {
    data.windows(2).position(|p| p == [255, tag]).unwrap()
}

fn padded(data: &[u8], size: usize) -> Vec<u8> {
    let mut out = vec![255, 216];
    let mut remaining = size - data.len();
    let mut index = 0;
    while remaining > 0 {
        let mut n = remaining.min(if index < 32 { 257 + index } else { 65537 });
        if (1..4).contains(&(remaining - n)) {
            n -= 4 - (remaining - n);
        }
        segment(&mut out, 0xe1, &vec![0; n - 4]);
        index += 1;
        remaining -= n;
    }
    out.extend(&data[2..]);
    out
}

#[test]
fn baseline_truncation_padding_restart_and_bad_tables() {
    let clean = image();
    let info = inspect(&[clean.clone(), vec![1, 2, 3]].concat(), false, &|| false).unwrap();
    assert_eq!(
        (info.width, info.height, info.size, info.validation),
        (16, 8, clean.len(), Validation::BaselineEntropy)
    );
    let mut broken = vec![vec![], vec![255, 216, 255, 217]];
    for n in 0..clean.len() {
        broken.push(clean[..n].to_vec());
    }
    for (marker_id, index, value) in [
        (0xc0, 5, 255),
        (0xc0, 6, 255),
        (0xc0, 9, 2),
        (0xc0, 11, 0x44),
        (0xdb, 5, 0),
        (0xdb, 4, 0x21),
        (0xc4, 5, 2),
        (0xc4, 21, 12),
        (0xc4, 39, 0x20),
        (0xc4, 39, 0x0b),
        (0xda, 6, 0x33),
        (0xda, 8, 62),
    ] {
        let mut bad = clean.clone();
        let at = marker(&bad, marker_id) + index;
        bad[at] = value;
        broken.push(bad);
    }
    let mut huge = clean.clone();
    let dims = marker(&huge, 0xc0) + 5;
    huge[dims..dims + 4].fill(255);
    broken.push(huge);
    let restart = header(2, 0, 1);
    for tail in [
        vec![63, 255, 210, 63],
        vec![0, 255, 208, 63],
        vec![63, 63],
        vec![63, 255, 208, 63, 0],
    ] {
        broken.push([restart.clone(), tail, vec![255, 217]].concat());
    }
    for mask in 0..8 {
        let mut decoder = Decoder::new(mask);
        let valid = [restart.clone(), vec![63, 255, 255, 208, 63, 255, 217]].concat();
        assert!(parse(&valid, true, &mut decoder, &|| false).is_ok());
        for (n, bad) in broken.iter().enumerate() {
            assert!(
                parse(bad, false, &mut decoder, &|| false).is_err(),
                "{n} {mask}"
            );
        }
        for tail in [0, 1, 2, 3, 7, 14] {
            let bad = [header(2, 0, 0), vec![tail, 255, 217]].concat();
            assert_eq!(
                parse(&bad, false, &mut decoder, &|| false),
                Err(Reject::Padding)
            );
        }
    }
}

#[test]
fn progressive_requires_initial_dc_and_ordered_refinement() {
    let mut start = header(2, 0, 0);
    let frame = marker(&start, 0xc0);
    start[frame + 1] = 0xc2;
    start.truncate(marker(&start, 0xda));
    let scans = |fields: &[[u8; 3]]| {
        let mut data = start.clone();
        for &[ss, se, shift] in fields {
            segment(&mut data, 0xda, &[1, 1, 0, ss, se, shift]);
            data.push(0x3f);
        }
        data.extend([255, 217]);
        data
    };
    let valid = scans(&[[0, 0, 1], [0, 0, 0x10], [1, 63, 0]]);
    assert_eq!(
        inspect(&valid, false, &|| false).unwrap().validation,
        Validation::ProgressiveEntropy
    );
    assert_eq!(inspect(&valid, true, &|| false), Err(Reject::Frame));
    for fields in [
        vec![[0, 1, 0]],
        vec![[1, 63, 0]],
        vec![[0, 0, 0], [0, 0, 0]],
        vec![[0, 0, 0x10]],
        vec![[0, 0, 2], [0, 0, 0x20]],
        vec![[0, 0, 0], [1, 4, 0], [3, 9, 0]],
    ] {
        assert_eq!(
            inspect(&scans(&fields), false, &|| false),
            Err(Reject::Scan)
        );
    }
}

#[test]
fn progressive_entropy_initial_refinement_and_scan_boundaries() {
    let progressive = |interval: u16, scans: &[(u8, u8, u8, u8, &[u8])]| {
        let mut data = header(2, 0, interval);
        let i = marker(&data, 0xc0);
        data[i + 1] = 0xc2;
        data.truncate(marker(&data, 0xda));
        for &(ss, se, shift, symbol, bits) in scans {
            if ss != 0 {
                let mut table = [0u8; 18];
                table[0] = 0x10;
                table[1] = 1;
                table[17] = symbol;
                segment(&mut data, 0xc4, &table);
            }
            segment(&mut data, 0xda, &[1, 1, 0, ss, se, shift]);
            data.extend_from_slice(bits);
        }
        data.extend([255, 217]);
        data
    };
    let dc = (0, 0, 1, 0, &[0x3f][..]);
    let ac = (1, 1, 1, 1, &[0x5f][..]);
    let valid = progressive(
        0,
        &[dc, ac, (0, 0, 0x10, 0, &[0x7f]), (1, 1, 0x10, 0, &[0x5f])],
    );
    let strict = |data: &[u8]| inspect_fragment(data, &|| false).0;
    let mut seed = 0xf63c9a7u32;
    let mut plain = Decoder::new(0);
    plain.trace = true;
    let mut fast = Decoder::new(7);
    for _ in 0..2 {
        assert!(parse(&valid, false, &mut fast, &|| false).is_ok());
    }
    assert!(fast.progressive.reused_scans > 0);
    // A shorter cut on a later tail must reuse earlier scans without clobbering
    // deeper prefix checkpoints saved by a longer cut.
    let mut multi = Decoder::new(7);
    assert!(parse(&valid, false, &mut multi, &|| false).is_ok());
    let first_sos = marker(&valid, 0xda);
    let second_sos = first_sos + 2 + marker(&valid[first_sos + 2..], 0xda);
    let mut short_tail = valid[..second_sos + 12].to_vec();
    short_tail.push(0x00);
    let _ = parse(&short_tail, false, &mut multi, &|| false);
    assert_eq!(multi.progressive.reused_scans, 1);
    let before = multi.progressive.reused_scans;
    assert!(parse(&valid, false, &mut multi, &|| false).is_ok());
    assert!(multi.progressive.reused_scans >= before + 3);
    for i in 0..1024 {
        let mut sample = valid.clone();
        for _ in 0..=i % 3 {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            let at = (seed as usize) % sample.len();
            sample[at] ^= (seed >> 24) as u8;
        }
        let expected = parse(&sample, false, &mut plain, &|| false).ok();
        assert_eq!(
            parse(&sample, false, &mut fast, &|| false).ok(),
            expected,
            "case {i}"
        );
    }
    assert_eq!(
        strict(&valid).unwrap().validation,
        Validation::ProgressiveEntropy
    );
    for n in 0..valid.len() {
        assert!(strict(&valid[..n]).is_err());
    }
    assert_eq!(inspect_fragment(&valid, &|| true).0, Err(Reject::Cancelled));
    let run = progressive(0, &[dc, (1, 63, 0, 0x10, &[0x3f])]);
    assert!(strict(&run).is_ok());
    let cut = padded(&run, run.len() + 512 - marker(&run, 0xda));
    let mut reverse = Fixture::new(4096);
    reverse.put(1536, &cut[..512]);
    reverse.put(0, &cut[512..]);
    let (found, paths) = guided(&mut reverse, 1536, 0, false);
    assert_eq!(found.len(), 1);
    assert_eq!(found[0].sha256, strict(&cut).unwrap().sha256);
    assert_eq!(found[0].validation, "progressive_entropy");
    assert_eq!(paths, [None]);
    let mut shortened = Fixture::new(4096);
    let mut early = cut.clone();
    early.truncate(512 + 11);
    early.extend([255, 217]);
    assert!(strict(&early).is_ok());
    shortened.put(0, &early);
    assert!(
        guided(&mut shortened, 0, cut.len() as u64, true)
            .0
            .is_empty()
    );
    // Truncating inside a scan is detectable. The last transmitted bit
    // position alone is not an independent indication of file length.
    let boundary = run.len() - 2;
    assert_eq!(inspect_fragment(&run[..boundary], &|| false).1, boundary);
    let mut alternate = run.clone();
    let sos = marker(&alternate, 0xda);
    let second = sos + 2 + marker(&alternate[sos + 2..], 0xda);
    alternate[sos + 6] = 1;
    alternate[second + 6] = 0x20;
    let info = strict(&alternate).unwrap();
    let mut f = Fixture::new(2048);
    f.put(1024, &alternate[..sos]);
    f.put(0, &alternate[sos..]);
    let candidate = Candidate {
        info,
        extents: vec![[1024, sos as u64], [0, (alternate.len() - sos) as u64]],
    };
    assert_eq!(f.verify(&candidate).unwrap(), alternate);
    f.put(0, &[0]);
    assert_eq!(f.verify(&candidate), Err(Error::SourceChanged));
    alternate[sos + 6] = 4;
    assert_eq!(strict(&alternate), Err(Reject::Scan));
    alternate[sos + 6] = 1;
    alternate[second + 6] = 0x40;
    assert_eq!(strict(&alternate), Err(Reject::Scan));
    let mut huge = run.clone();
    let at = marker(&huge, 0xc2) + 5;
    huge[at..at + 4].copy_from_slice(&[2, 98, 255, 255]);
    assert!(strict(&huge).is_err());
    let restart = &[0x7f, 255, 208, 0x7f][..];
    let initial = (0, 0, 0, 0, restart);
    // A valid sequence alone cannot prove that all restart intervals remain.
    let mut missing_cycle = progressive(1, &[initial]);
    let width = marker(&missing_cycle, 0xc2) + 7;
    missing_cycle[width..width + 2].copy_from_slice(&80u16.to_be_bytes());
    assert_eq!(
        inspect(&missing_cycle, false, &|| false),
        Err(Reject::Restart)
    );
    assert!(strict(&progressive(1, &[initial, (1, 63, 0, 0, restart)])).is_ok());
    for (bad, why) in [
        (progressive(0, &[(0, 0, 0, 0, &[0])]), Reject::Padding),
        (
            progressive(0, &[(0, 0, 0, 0, &[0x3f, 0])]),
            Reject::ExtraEntropy,
        ),
        (
            progressive(0, &[dc, (1, 63, 0, 0x20, &[0x1f])]),
            Reject::Coefficient,
        ),
        (
            progressive(0, &[dc, (1, 15, 0, 0xf0, &[0x3f])]),
            Reject::Coefficient,
        ),
        (
            progressive(0, &[dc, ac, (1, 1, 0x10, 2, &[0x3f])]),
            Reject::Coefficient,
        ),
        (
            progressive(0, &[dc, ac, (1, 1, 0x10, 0, &[0x3f])]),
            Reject::ShortEntropy,
        ),
        (
            progressive(1, &[(0, 0, 0, 0, &[0x7f, 255, 209, 0x7f])]),
            Reject::Restart,
        ),
        (
            progressive(1, &[initial, (1, 63, 0, 0x10, &[0x3f])]),
            Reject::Restart,
        ),
    ] {
        assert_eq!(inspect(&bad, false, &|| false), Err(why));
        assert_eq!(strict(&bad), Err(why));
    }
}

#[test]
fn exact_keys_bind_every_header_byte_and_prefix_resumes_inside_a_byte_and_after_restart() {
    // Four MCUs take twelve bits. Check the buffered four bits on resume.
    let base = header(6, 1, 0);
    let first = [base.clone(), vec![0, 0, 63, 255, 217]].concat();
    let changed = [base.clone(), vec![0, 0, 62, 255, 217]].concat();
    let mut restart = header(10, 0, 2);
    for i in 0..4 {
        restart.extend([15, 255, 208 + i]);
    }
    restart.extend([15, 255, 217]);
    let mut wrong = restart.clone();
    let marker_at = marker(&wrong, 211);
    wrong[marker_at + 1] = 208;
    let mut traced = Decoder::new(7);
    traced.trace = true;
    for input in [&wrong, &restart, &wrong, &wrong] {
        let (verdict, cursor) = inspect_fragment(input, &|| false);
        assert_eq!(parse(input, true, &mut traced, &|| false), verdict);
        assert_eq!(traced.cursor, cursor);
    }
    assert_eq!(traced.hits, 0);
    for mask in 0..8 {
        let mut decoder = Decoder::new(mask);
        for data in [&first, &first, &changed, &restart, &wrong, &restart] {
            let expected = inspect(data, true, &|| false);
            assert_eq!(parse(data, true, &mut decoder, &|| false), expected);
        }
        assert_eq!(decoder.hits > 0, mask & 2 != 0);
        assert_eq!(decoder.resumes > 0, mask & 4 != 0);
        assert_eq!(inspect(&changed, true, &|| false), Err(Reject::Padding));
        assert_eq!(inspect(&wrong, true, &|| false), Err(Reject::Restart));
        for (tag, index, value) in [
            (0xc0, 8, 56),
            (0xc0, 11, 0x21),
            (0xc4, 21, 1),
            (0xdd, 5, 3),
            (0xdb, 5, 2),
        ] {
            let mut other = restart.clone();
            let at = marker(&other, tag) + index;
            other[at] = value;
            let before = (decoder.hits, decoder.resumes);
            assert_eq!(
                parse(&other, true, &mut decoder, &|| false),
                inspect(&other, true, &|| false)
            );
            assert_eq!(before, (decoder.hits, decoder.resumes));
        }
    }
}

#[test]
fn cancellation_is_not_a_validation_or_cache_entry() {
    let mut data = header(512, 0, 0);
    data.extend([0; 128]);
    data.extend([255, 217]);
    let mut midway = false;
    for cut in 1..=32 {
        let mut decoder = Decoder::new(7);
        let calls = Cell::new(0);
        let stop = || {
            calls.set(calls.get() + 1);
            calls.get() == cut
        };
        assert_eq!(
            parse(&data, false, &mut decoder, &stop),
            Err(Reject::Cancelled)
        );
        assert!(decoder.mcus <= 256);
        midway = decoder.mcus == 256;
        assert!(parse(&data, false, &mut decoder, &|| false).is_ok());
        assert_eq!((decoder.hits, decoder.resumes), (0, 0));
        if midway {
            break;
        }
    }
    assert!(midway);
    let calls = Cell::new(0);
    let mut long = header(1, 0, 0);
    long.extend(vec![255; CHECK_BYTES * 3]);
    assert_eq!(
        inspect(&long, false, &|| {
            calls.set(calls.get() + 1);
            calls.get() >= 8
        }),
        Err(Reject::Cancelled)
    );
    for data in [&[255, 216, 255][..], &[]] {
        assert_eq!(inspect(data, false, &|| true), Err(Reject::Cancelled));
    }
}

#[test]
fn tiny_eoi_reads_do_not_fragment_a_later_sequential_read() {
    struct Counting(Vec<usize>);
    impl Source for Counting {
        fn size(&self) -> u64 {
            2 << 20
        }
        fn read_at(&mut self, _: u64, out: &mut [u8]) -> crate::Result<usize> {
            self.0.push(out.len());
            out.fill(41);
            Ok(out.len())
        }
    }
    let mut source = Counting(vec![]);
    let mut cache = ReadCache::default();
    let mut left = 2 << 20;
    let mut buf = [0; 65536];
    let mut r = Reader::new(&mut source, &|| false).unwrap();
    cache.read(&mut r, 0, &mut buf, &mut left).unwrap();
    for tail in 0..128u64 {
        for cut in 0..8 {
            cache
                .read(
                    &mut r,
                    65536 + tail * 4096 + cut * 512 + 510,
                    &mut [0; 2],
                    &mut left,
                )
                .unwrap();
        }
    }
    let before = left;
    cache.read(&mut r, 0, &mut buf, &mut left).unwrap();
    assert_eq!(before, left, "warm prefix evicted");
    cache.read(&mut r, 65536, &mut buf, &mut left).unwrap();
    assert!(buf.iter().all(|b| *b == 41));
    assert!(!source.0.contains(&510));
}
