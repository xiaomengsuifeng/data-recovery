use super::*;

struct Bytes(Vec<u8>);
impl crate::Source for Bytes {
    fn size(&self) -> u64 {
        self.0.len() as u64
    }
    fn read_at(&mut self, offset: u64, dst: &mut [u8]) -> Result<usize> {
        let pos = offset as usize;
        dst.copy_from_slice(&self.0[pos..pos + dst.len()]);
        Ok(dst.len())
    }
}

fn catalog(size: u64) -> Catalog {
    Catalog {
        initial_s: 0.,
        additional_s: 0.,
        volume: Volume {
            area: Window::whole(size),
            sector: 512,
            cluster: 512,
            count: size / 512,
            record: 1024,
            index: 4096,
            mft: 4,
        },
        mft: None,
        files: vec![],
        stats: Stats::default(),
        limit: 100,
    }
}

#[test]
fn every_eight_cluster_pattern_keeps_only_free_initialized_bytes_in_order() {
    let data: Vec<_> = (0..9u16 * 512).map(|n| (n % 251) as u8).collect();
    let mut src = Bytes(data.clone());
    let mut r = Reader::new(&mut src, &|| false).unwrap();
    let size = 8 * 512;
    for mask in 0..=255u16 {
        let mut cat = catalog(data.len() as u64);
        let bits = Allocation::new(r.root(), 512, (mask << 1).to_le_bytes().into()).unwrap();
        let valid = if mask % 2 == 0 { size - 71 } else { size };
        let stream = Stream {
            size,
            valid,
            runs: vec![Run {
                vcn: 0,
                lcn: Some(1),
                count: 8,
            }],
            inline: None,
        };
        cat.surviving(&mut r, &bits, File::new("ntfs_log", size), stream)
            .unwrap();
        let expected: Vec<_> = (0..valid)
            .filter(|i| mask & (1 << (i / 512)) == 0)
            .collect();
        let mut found = vec![];
        let mut end = None;
        for (idx, file) in cat.files().iter().enumerate() {
            assert!(file.fragment());
            assert!(end.is_none_or(|prev| prev < file.file_offset));
            let stop = file.file_offset + file.size;
            found.extend(file.file_offset..stop);
            end = Some(stop);
            let mut bytes = Vec::new();
            let hash = cat
                .extract(&mut r, idx, |b| {
                    bytes.extend_from_slice(b);
                    Ok(())
                })
                .unwrap();
            assert_eq!(
                &bytes,
                &data[512 + file.file_offset as usize..512 + stop as usize]
            );
            assert_eq!(hash, hex(&Sha256::digest(bytes)));
        }
        assert_eq!(found, expected, "mask {mask}");
    }
}

#[test]
fn read_errors_digest_changes_and_write_failures_propagate() {
    let mut cat = catalog(512);
    let mut f = File::new("ntfs_log", 512);
    f.extents.push(Extent {
        file_offset: 0,
        image_offset: Some(0),
        length: 512,
    });
    f.sha256 = Some(hex(&Sha256::digest([0; 512])));
    cat.add(f).unwrap();
    let mut src = Bytes(vec![1; 512]);
    let mut r = Reader::new(&mut src, &|| true).unwrap();
    assert_eq!(cat.extract(&mut r, 0, |_| panic!()), Err(Error::Cancelled));
    let mut r = Reader::new(&mut src, &|| false).unwrap();
    assert_eq!(
        cat.extract(&mut r, 0, |_| Err(Error::Output)),
        Err(Error::Output)
    );
    assert_eq!(
        cat.extract(&mut r, 0, |_| Ok(())),
        Err(Error::SourceChanged)
    );
    assert_eq!(
        cat.extract(&mut r, 1, |_| panic!()),
        Err(Error::InvalidSelection)
    );
    struct Short;
    impl crate::Source for Short {
        fn size(&self) -> u64 {
            512
        }
        fn read_at(&mut self, _: u64, _: &mut [u8]) -> Result<usize> {
            Ok(511)
        }
    }
    let mut source = Short;
    let mut r = Reader::new(&mut source, &|| false).unwrap();
    assert_eq!(cat.extract(&mut r, 0, |_| panic!()), Err(Error::ShortRead));
    assert_eq!(r.checkpoint(), Err(Error::ShortRead));
}

#[test]
fn path_requires_unique_full_generation_references_and_a_bounded_parent_chain() {
    let root = (7 << 48) | 5;
    let leaf = Names::from([(6, String::from("子.txt"))]);
    let mut tree = BTreeMap::from([(6, Names::from([(root, "目录".into())]))]);
    assert_eq!(index::path(root, &leaf, &tree).unwrap(), "/目录/子.txt");
    assert_eq!(index::path(root + (1 << 48), &leaf, &tree), None);
    tree.get_mut(&6).unwrap().insert((root, "别名".into()));
    assert_eq!(index::path(root, &leaf, &tree), None);
    tree.insert(6, leaf.clone());
    assert_eq!(index::path(root, &leaf, &tree), None);
    for i in 6..69 {
        let parent = if i == 68 { root } else { i + 1 };
        tree.insert(i, Names::from([(parent, i.to_string())]));
    }
    assert!(index::path(root, &leaf, &tree).is_some());
    tree.insert(69, leaf);
    assert_eq!(
        index::path(root, &Names::from([(69, "too".into())]), &tree),
        None
    );
}

#[test]
fn runlists_use_signed_deltas_through_holes_and_enforce_endpoints() {
    let mut a = [0; 80];
    a[4] = 80;
    a[8] = 1;
    a[13] = 128;
    a[24] = 3;
    a[32] = 64;
    a[64..73].copy_from_slice(&[0x11, 2, 8, 1, 1, 0x11, 1, 0xfd, 0]);
    let result = runs(&a, 10, true).unwrap();
    assert_eq!(
        result
            .iter()
            .map(|r| (r.vcn, r.lcn, r.count))
            .collect::<Vec<_>>(),
        [(0, Some(8), 2), (2, None, 1), (3, Some(5), 1)]
    );
    for (offset, value) in [
        (71, 0xf7),
        (70, 0),
        (69, 0x99),
        (66, 9),
        (65, 0),
        (24, 4),
        (13, 0),
        (12, 1),
        (32, 80),
    ] {
        let mut bad = a;
        bad[offset] = value;
        assert!(runs(&bad, 10, true).is_err(), "{offset}");
    }
}

#[test]
fn usa_restoration_requires_all_sector_trailers() {
    let mut b = [0; 1024];
    b[..4].copy_from_slice(b"FILE");
    b[4] = 48;
    b[6] = 3;
    b[48..54].copy_from_slice(&[23, 4, 1, 2, 3, 4]);
    for i in [510, 1022] {
        b[i..i + 2].copy_from_slice(&[23, 4]);
    }
    for i in [0, 4, 6, 48, 510, 1023] {
        let mut bad = b;
        bad[i] ^= 1;
        assert!(fix(&mut bad, b"FILE").is_err());
    }
    fix(&mut b, b"FILE").unwrap();
    assert_eq!(b[510..512], [1, 2]);
    assert_eq!(b[1022..], [3, 4]);
}

#[test]
fn png_signature_across_a_scan_boundary_still_requires_free_bytes_and_matching_crc() {
    let mut png = b"\x89PNG\r\n\x1a\n".to_vec();
    let mut chunk = |kind: &[u8; 4], bytes: &[u8]| {
        png.extend((bytes.len() as u32).to_be_bytes());
        let start = png.len();
        png.extend(kind);
        png.extend(bytes);
        png.extend(crc32fast::hash(&png[start..]).to_be_bytes());
    };
    chunk(b"IHDR", &[0, 0, 0, 1, 0, 0, 0, 1, 8, 0, 0, 0, 0]);
    chunk(b"IDAT", &[0x78, 1, 1, 2, 0, 253, 255, 0, 0, 0, 2, 0, 1]);
    chunk(b"IEND", &[]);
    let boundary = 1 << 20;
    for (bad_crc, blocked, want) in [(false, false, 1), (true, false, 0), (false, true, 0)] {
        let mut buffer = vec![0; boundary + 512];
        let at = boundary - 4;
        buffer[at..at + png.len()].copy_from_slice(&png);
        if bad_crc {
            buffer[at + png.len() - 1] ^= 1
        }
        let mut map = vec![0; 257];
        map[256] = blocked as u8;
        let mut src = Bytes(buffer);
        let mut r = Reader::new(&mut src, &|| false).unwrap();
        let mut cat = catalog(r.root().length());
        let table = Table {
            records: Records::default(),
            mft: Stream {
                size: 0,
                valid: 0,
                runs: vec![],
                inline: None,
            },
            bits: Allocation::new(r.root(), 512, map).unwrap(),
            root: 5,
        };
        png::scan(&mut r, &table, &mut cat).unwrap();
        assert_eq!(cat.files.len(), want);
        if want == 1 {
            assert_eq!(cat.files[0].extents[0].image_offset, Some(at as u64));
            assert_eq!(cat.files[0].sha256, Some(hex(&Sha256::digest(&png))));
            assert_eq!(cat.files[0].path, None);
        }
    }
}

#[test]
fn metadata_range_crosses_noncontiguous_mft_runs_and_rejects_holes() {
    let mut data = Bytes((0..16).flat_map(|n| vec![n; 512]).collect());
    let mut r = Reader::new(&mut data, &|| false).unwrap();
    let v = catalog(8192).volume;
    let mut stream = Stream {
        size: 4096,
        valid: 4096,
        inline: None,
        runs: vec![
            Run {
                vcn: 0,
                lcn: Some(9),
                count: 3,
            },
            Run {
                vcn: 3,
                lcn: Some(1),
                count: 5,
            },
        ],
    };
    let mut buf = [0; 1024];
    stream.read_range(&mut r, &v, 1024, &mut buf).unwrap();
    assert_eq!(&buf[..512], &[11; 512]);
    assert_eq!(&buf[512..], &[1; 512]);
    assert!(stream.read_range(&mut r, &v, 3073, &mut buf).is_err());
    stream.runs[1].lcn = None;
    assert!(stream.read_range(&mut r, &v, 1024, &mut buf).is_err());
}

#[test]
fn compacted_resident_file_re_reads_mft_and_detects_tampering() {
    let payload = b"resident-ntfs-payload";
    let mut rec = vec![0u8; 1024];
    rec[..4].copy_from_slice(b"FILE");
    rec[4..6].copy_from_slice(&48u16.to_le_bytes()); // USA offset
    rec[6..8].copy_from_slice(&3u16.to_le_bytes()); // USA count (2 sectors + 1)
    rec[16..18].copy_from_slice(&4u16.to_le_bytes()); // seq = 4 (deleted gen = 3)
    rec[20..22].copy_from_slice(&56u16.to_le_bytes()); // first attr
    rec[28..32].copy_from_slice(&1024u32.to_le_bytes()); // alloc size
    rec[44..48].copy_from_slice(&1u32.to_le_bytes()); // record #1
    rec[48..54].copy_from_slice(&[7, 9, 0, 0, 0, 0]);
    rec[510..512].copy_from_slice(&[7, 9]);
    rec[1022..1024].copy_from_slice(&[7, 9]);
    let attr_len = (24 + payload.len()).next_multiple_of(8);
    rec[56..60].copy_from_slice(&0x80u32.to_le_bytes());
    rec[60..64].copy_from_slice(&(attr_len as u32).to_le_bytes());
    rec[72..76].copy_from_slice(&(payload.len() as u32).to_le_bytes());
    rec[76..78].copy_from_slice(&24u16.to_le_bytes());
    rec[80..80 + payload.len()].copy_from_slice(payload);
    let end = 56 + attr_len;
    rec[end..end + 4].copy_from_slice(&u32::MAX.to_le_bytes());
    rec[24..28].copy_from_slice(&((end + 8) as u32).to_le_bytes());

    let mut image = vec![0u8; 4096];
    image[2048..3072].copy_from_slice(&rec);
    let mut cat = catalog(image.len() as u64);
    cat.mft = Some(Stream {
        size: 2048,
        valid: 2048,
        runs: vec![Run {
            vcn: 0,
            lcn: Some(2),
            count: 4,
        }],
        inline: None,
    });
    let mut f = File::new("ntfs_metadata", payload.len() as u64);
    f.record = Some(1);
    f.sequence = 3;
    f.path = Some("/doc.txt".into());
    f.observed = Some("/doc.txt".into());
    f.inline = Some(payload.to_vec());
    f.sha256 = Some(hex(&Sha256::digest(payload)));
    let (path, _) = f.compact();
    assert_eq!(path.as_deref(), Some("/doc.txt"));
    assert!(f.has_path());
    assert!(f.path.is_none() && f.observed.is_none() && f.inline.is_none());
    cat.add(f).unwrap();

    let mut src = Bytes(image.clone());
    let mut r = Reader::new(&mut src, &|| false).unwrap();
    let mut out = Vec::new();
    let sha = cat
        .extract(&mut r, 0, |b| {
            out.extend_from_slice(b);
            Ok(())
        })
        .unwrap();
    assert_eq!(out, payload);
    assert_eq!(sha, hex(&Sha256::digest(payload)));

    image[2048 + 80] ^= 1;
    let mut tampered = Bytes(image);
    let mut r = Reader::new(&mut tampered, &|| false).unwrap();
    assert_eq!(
        cat.extract(&mut r, 0, |_| Ok(())),
        Err(Error::SourceChanged)
    );
}
