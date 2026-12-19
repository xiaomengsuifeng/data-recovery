#[cfg(any(test, feature = "r2-qa"))]
use crate::Batch;
use crate::{Candidate, Checkpoint, Config, checkpoint::StreamBatch};
use rusqlite::{
    Connection, OpenFlags, OptionalExtension, TransactionBehavior, config::DbConfig, limits::Limit,
    params,
};
use shihui_core::{Error, Result};
use shihui_platform::{Directory, Output};
use std::{collections::BTreeMap, fs::File, path::Path, time::Duration};

pub(crate) struct StreamMeta<'a> {
    pub records: u64,
    pub count: usize,
    pub skipped: &'a BTreeMap<&'static str, u64>,
    pub end_of_directory: bool,
    pub pending: usize,
}

fn row_matches(row: &rusqlite::Row<'_>, c: &Candidate, seq: u64) -> Result<bool> {
    Ok(db(candidate(row))? == *c
        && db(row.get::<_, String>(7))? == name_key(c)
        && db(row.get::<_, u64>(8))? == seq
        && db(row.get::<_, u64>(9))? == 0
        && db(row.get::<_, u64>(10))? == c.size
        && db(row.get::<_, Option<u64>>(11))?.is_none()
        && db(row.get::<_, String>(12))? == if c.size == 0 { "empty" } else { "logical_only" })
}

const DB: &str = "session.sqlite3";
const WAL: &str = "session.sqlite3-wal";
const SHM: &str = "session.sqlite3-shm";
const LOCK: &str = "writer.lock";
const VERSION: i64 = 1;
const APP: i64 = 1397248562;

pub(crate) fn db<T>(value: rusqlite::Result<T>) -> Result<T> {
    value.map_err(|e| match e.sqlite_error_code() {
        Some(rusqlite::ErrorCode::DatabaseBusy | rusqlite::ErrorCode::DatabaseLocked) => {
            Error::SessionBusy
        }
        Some(
            rusqlite::ErrorCode::DiskFull
            | rusqlite::ErrorCode::SystemIoFailure
            | rusqlite::ErrorCode::ReadOnly,
        ) => Error::Output,
        _ => Error::InvalidSession,
    })
}

pub(crate) struct Store {
    pub conn: Connection,
    pub config: Config,
    pub identity: String,
    _files: SessionFiles,
    _writer: Option<File>,
    pub dir: Directory,
}

struct SessionFiles {
    _db: File,
    _shm: Option<File>,
    immutable: bool,
}

// Unix flock is advisory and independent of SQLite's record locks. A live
// shared session can keep using SQLite's WAL index. For an abandoned log
// take the private path, which also takes SQLite's own exclusive lock.
#[cfg(not(windows))]
fn private_wal(file: &File, write: bool, wal: bool) -> Result<bool> {
    if !write && wal {
        match file.try_lock() {
            Ok(()) => return Ok(true),
            Err(std::fs::TryLockError::WouldBlock) => {}
            Err(_) => return Err(Error::Io),
        }
    }
    file.try_lock_shared().map_err(|_| Error::SessionBusy)?;
    Ok(false)
}

fn writer_lock(dir: &Directory, write: bool) -> Result<Option<File>> {
    let lock = dir.session_file(LOCK)?.ok_or(Error::InvalidSession)?;
    if lock.metadata().map_err(|_| Error::Io)?.len() != 0 {
        return Err(Error::InvalidSession);
    }
    if write {
        lock.try_lock().map_err(|_| Error::SessionBusy)?;
        Ok(Some(lock))
    } else {
        Ok(None)
    }
}

// immutable=1 skips SQLite's locks and ignores WAL. Only use it while a
// Windows deny-write/delete handle pins the checked main file. Recheck
// sidecars *after* pinning, including the rollback journal.
#[cfg(windows)]
fn archive(dir: &Directory) -> Result<(Connection, File)> {
    use std::io::Read;
    let mut pin = dir.pin_idle_file(DB)?.ok_or(Error::SessionBusy)?;
    for name in [WAL, SHM, "session.sqlite3-journal"] {
        if dir.session_file(name)?.is_some() {
            return Err(Error::SessionReadOnly);
        }
    }
    let mut header = [0; 20];
    pin.read_exact(&mut header)
        .map_err(|_| Error::InvalidSession)?;
    // SQLite reports "delete" for an immutable connection. Check the
    // persistent read/write format versions independently before opening.
    if &header[..16] != b"SQLite format 3\0" || header[18..] != [2, 2] {
        return Err(Error::InvalidSession);
    }
    // Keep the verbatim Windows prefix through SQLite URI parsing. The
    // long-path VFS alone does not add it for a drive path over MAX_PATH.
    let path = dir.path().join(DB);
    let extended = shihui_platform::extended_path(&path);
    let path = extended
        .as_deref()
        .unwrap_or(path.as_os_str())
        .to_str()
        .ok_or(Error::BadPath)?
        .replace('%', "%25")
        .replace('#', "%23")
        .replace('?', "%3F")
        .replace('\\', "%5C");
    let uri = format!("file:{path}?mode=ro&immutable=1");
    let flags = OpenFlags::SQLITE_OPEN_READ_ONLY
        | OpenFlags::SQLITE_OPEN_URI
        | OpenFlags::SQLITE_OPEN_NO_MUTEX
        | OpenFlags::SQLITE_OPEN_NOFOLLOW;
    let conn = db(Connection::open_with_flags_and_vfs(
        uri,
        flags,
        "win32-longpath",
    ))?;
    Ok((conn, pin))
}

fn connect(dir: &Directory, write: bool) -> Result<(Connection, SessionFiles)> {
    let file = dir.session_file(DB)?.ok_or(Error::InvalidSession)?;
    let wal = dir.session_file(WAL)?.is_some();
    let shm = dir.session_file(SHM)?;
    if (shm.is_some() && !wal) || dir.session_file("session.sqlite3-journal")?.is_some() {
        return Err(Error::InvalidSession);
    }
    // An idle, already present SHM must not be reinitialised on open. Keep
    // its read handle for the connection lifetime. A live SQLite writer or
    // reader already owns the writable mapping and manages its lifetime.
    #[cfg(windows)]
    let pinned = if !write && shm.is_some() {
        let pin = dir.pin_idle_file(SHM)?;
        if pin.is_none() && (dir.pin_idle_file(DB)?.is_some() || dir.pin_idle_file(WAL)?.is_some())
        {
            // A foreign handle on SHM alone must never authorize checkpointing.
            return Err(Error::SessionBusy);
        }
        pin
    } else {
        None
    };
    #[cfg(windows)]
    let private = wal && shm.is_none();
    #[cfg(not(windows))]
    let (pinned, private) = (None::<File>, private_wal(&file, write, wal)?);
    // Only the session index (never the source image) uses SQLite. A read-only
    // SQLite handle creates WAL sidecars but cannot retire them on last close.
    // Let SQLite manage its own transient files, and forbid all SQL writes on
    // readers before the first access to the database.
    let access = if pinned.is_some() {
        OpenFlags::SQLITE_OPEN_READ_ONLY
    } else {
        OpenFlags::SQLITE_OPEN_READ_WRITE
    };
    let flags = access | OpenFlags::SQLITE_OPEN_NO_MUTEX | OpenFlags::SQLITE_OPEN_NOFOLLOW;
    let path = dir.path().join(DB);
    // Directory has already checked the absolute drive path and locked
    // its parents. Include room for SQLite's journal and WAL suffixes.
    #[cfg(windows)]
    let conn = if let Some(extended) = shihui_platform::extended_path(&path) {
        db(Connection::open_with_flags_and_vfs(
            extended,
            flags,
            "win32-longpath",
        ))?
    } else {
        db(Connection::open_with_flags(path, flags))?
    };
    #[cfg(not(windows))]
    let conn = db(Connection::open_with_flags(path, flags))?;
    let readonly = db(conn.is_readonly(rusqlite::MAIN_DB))?;
    #[cfg(windows)]
    let no_sidecars = (!wal || (write && shm.is_none())) && !dir.can_add_file()?;
    #[cfg(not(windows))]
    let no_sidecars = false;
    let immutable = no_sidecars || (readonly && pinned.is_none());
    if immutable && (write || wal) {
        return Err(Error::SessionReadOnly);
    }
    #[cfg(windows)]
    let (conn, file) = if immutable {
        drop(conn);
        archive(dir)?
    } else {
        (conn, file)
    };
    #[cfg(not(windows))]
    if immutable {
        return Err(Error::SessionReadOnly);
    }
    if write && wal {
        db(conn.set_db_config(DbConfig::SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, true))?;
    }
    if !write {
        db(conn.execute_batch("PRAGMA query_only=ON"))?;
        if private {
            // A pre-existing log may contain the only copy of a commit.
            // Read its index in memory without rebuilding the on-disk SHM
            // or checkpointing the log into the original database on close.
            db(conn.set_db_config(DbConfig::SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, true))?;
            db(conn.execute_batch("PRAGMA locking_mode=EXCLUSIVE"))?;
        }
    }
    db(conn.busy_timeout(Duration::from_millis(500)))?;
    db(conn.set_limit(Limit::SQLITE_LIMIT_LENGTH, 1024 * 1024))?;
    db(conn.set_limit(Limit::SQLITE_LIMIT_ATTACHED, 0))?;
    db(conn.set_db_config(DbConfig::SQLITE_DBCONFIG_ENABLE_TRIGGER, false))?;
    db(conn.set_db_config(DbConfig::SQLITE_DBCONFIG_DEFENSIVE, true))?;
    db(conn.execute_batch(
        "PRAGMA trusted_schema=OFF; PRAGMA foreign_keys=ON;
        PRAGMA cache_size=-131072; PRAGMA mmap_size=0; PRAGMA synchronous=FULL;
        PRAGMA wal_autocheckpoint=16384; PRAGMA temp_store=MEMORY;",
    ))?;
    Ok((
        conn,
        SessionFiles {
            _db: file,
            _shm: pinned,
            immutable,
        },
    ))
}

impl Store {
    pub fn create(target: Output, config: &Config) -> Result<Self> {
        let dir = target.create()?;
        dir.new_file(LOCK)?;
        dir.new_file(DB)?;
        let writer = writer_lock(&dir, true)?;
        let (mut conn, files) = connect(&dir, true)?;
        let mode: String = db(conn.query_row("PRAGMA journal_mode=WAL", [], |r| r.get(0)))?;
        if mode != "wal" {
            return Err(Error::Output);
        }
        let tx = db(conn.transaction_with_behavior(TransactionBehavior::Immediate))?;
        db(tx.execute_batch(include_str!("schema.sql")))?;
        let json = serde_json::to_string(config).map_err(|_| Error::InvalidSession)?;
        let identity = db(tx.query_row(
            "INSERT INTO session(singleton,config) VALUES(1,?1) RETURNING identity",
            [json],
            |row| row.get(0),
        ))?;
        db(tx.commit())?;
        Ok(Self {
            conn,
            _files: files,
            _writer: writer,
            dir,
            config: config.clone(),
            identity,
        })
    }

    pub fn open(path: &Path, write: bool) -> Result<Self> {
        Self::open_checked(path, write, &[])
    }

    pub fn open_selection(path: &Path, ids: &[String]) -> Result<Self> {
        Self::open_checked(path, true, ids)
    }

    fn open_checked(path: &Path, write: bool, ids: &[String]) -> Result<Self> {
        let dir = Directory::open(path)?;
        let writer = writer_lock(&dir, write)?;
        // A writable SQLite connection can checkpoint an old log even when
        // its first SQL statement rejects the session. Probe without changing
        // the files, then recheck on the actual writer under its own lock.
        if write && dir.session_file(WAL)?.is_some() {
            let (mut probe, files) = connect(&dir, false)?;
            Self::validate(&mut probe, files.immutable)?;
            // An invalid selection must not even rebuild an existing SHM.
            // select() checks every id again in the actual write transaction.
            if !ids.is_empty() {
                let mut exists = db(probe.prepare("SELECT 1 FROM candidates WHERE id=?1"))?;
                for id in ids {
                    if !db(exists.exists([id]))? {
                        return Err(Error::InvalidSelection);
                    }
                }
            }
        }
        let (mut conn, files) = connect(&dir, write)?;
        let (config, identity) = Self::validate(&mut conn, files.immutable)?;
        if write {
            db(conn.set_db_config(DbConfig::SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, false))?;
        }
        Ok(Self {
            conn,
            _files: files,
            _writer: writer,
            dir,
            config,
            identity,
        })
    }

    fn validate(conn: &mut Connection, immutable: bool) -> Result<(Config, String)> {
        let (app, version, mode): (i64, i64, String) = (
            db(conn.query_row("PRAGMA application_id", [], |r| r.get(0)))?,
            db(conn.query_row("PRAGMA user_version", [], |r| r.get(0)))?,
            db(conn.query_row("PRAGMA journal_mode", [], |r| r.get(0)))?,
        );
        if app != APP || version != VERSION {
            return Err(Error::Version);
        }
        if mode != "wal" && !(immutable && mode == "delete") {
            return Err(Error::InvalidSession);
        }
        let tx = db(conn.transaction())?;
        let (identity, raw): (String, String) = db(tx.query_row(
            "SELECT identity,config FROM session WHERE singleton=1",
            [],
            |r| Ok((r.get(0)?, r.get(1)?)),
        ))?;
        let config: Config = serde_json::from_str(&raw).map_err(|_| Error::InvalidSession)?;
        if identity.len() != 32
            || !(1..=crate::MAX_CANDIDATES).contains(&config.limit)
            || !crate::commands::valid_id(&config.sha256)
        {
            return Err(Error::InvalidSession);
        }
        if config.algorithm != crate::native::ALGORITHM && !crate::is_fixture(&config) {
            return Err(Error::Version);
        }
        validate_progress(&tx, config.limit)?;
        db(tx.commit())?;
        Ok((config, identity))
    }

    /// Keep replay and selection on one WAL snapshot. The callback only borrows
    /// the store, so this read transaction cannot nest a mutable browse operation.
    pub fn read_snapshot<T>(&self, read: impl FnOnce(&Self) -> Result<T>) -> Result<T> {
        let tx = db(self.conn.unchecked_transaction())?;
        let result = read(self)?;
        db(tx.commit())?;
        Ok(result)
    }

    pub fn checkpoint(&self) -> Result<Option<Checkpoint>> {
        let cp = checkpoint(&self.conn)?;
        // Only resume pays for exact row counts. Replay checks the contents in order.
        let expected = cp.as_ref().map_or(0, |p| p.candidates);
        let (files, ranges): (u64, u64) = db(self.conn.query_row(
            "SELECT (SELECT count(*) FROM candidates), (SELECT count(*) FROM ranges)",
            [],
            |r| Ok((r.get(0)?, r.get(1)?)),
        ))?;
        if files != expected || ranges != expected {
            return Err(Error::InvalidSession);
        }
        Ok(cp)
    }

    /// An externally supplied checkpoint alone does not prove the rows on disk.
    #[cfg(feature = "r2-qa")]
    pub fn compare(&self, b: &Batch, cp: &Checkpoint) -> Result<()> {
        let seq = cp.sequence;
        let marker = serde_json::to_string(cp).map_err(|_| Error::InvalidSession)?;
        let coverage: bool = db(self.conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM coverage WHERE sequence=? AND directory IS ?
             AND records=? AND end_of_directory=? AND checkpoint=?)",
            params![seq, b.directory, b.records, b.end_of_directory, marker],
            |r| r.get(0),
        ))?;
        if !coverage {
            return Err(Error::InvalidSession);
        }
        let mut stmt = db(self.conn.prepare_cached(
            "SELECT id,inode,raw_path,original_path,size,mtime,crtime,name_key,sequence,
             logical_start,length,physical_start,kind FROM candidates JOIN ranges USING(row_no)
             WHERE row_no>? AND row_no<=? ORDER BY row_no",
        ))?;
        let mut rows =
            db(stmt.query(params![cp.candidates - b.files.len() as u64, cp.candidates]))?;
        for c in &b.files {
            let row = db(rows.next())?.ok_or(Error::InvalidSession)?;
            if !row_matches(row, c, seq)? {
                return Err(Error::InvalidSession);
            }
        }
        if db(rows.next())?.is_some() {
            return Err(Error::InvalidSession);
        }
        if !b.discovered.is_empty() {
            return Err(Error::InvalidSession);
        }
        if let Some(dir) = b.directory
            && b.end_of_directory
            && db(self.conn.query_row(
                "SELECT finished FROM directories WHERE record=?",
                [dir],
                |r| r.get::<_, u64>(0),
            ))? != seq
        {
            return Err(Error::InvalidSession);
        }
        self.check_diagnostics(seq, &b.skipped)
    }

    fn check_diagnostics(&self, seq: u64, skipped: &BTreeMap<&'static str, u64>) -> Result<()> {
        let mut diag = db(self.conn.prepare_cached(
            "SELECT reason,occurrences FROM diagnostics WHERE sequence=? ORDER BY reason",
        ))?;
        let mut rows = db(diag.query([seq]))?;
        for (reason, n) in skipped {
            let row = db(rows.next())?.ok_or(Error::InvalidSession)?;
            if db(row.get::<_, String>(0))? != *reason || db(row.get::<_, u64>(1))? != *n {
                return Err(Error::InvalidSession);
            }
        }
        if db(rows.next())?.is_some() {
            return Err(Error::InvalidSession);
        }
        Ok(())
    }

    fn check_native_header(&self, meta: &StreamMeta<'_>, cp: &Checkpoint) -> Result<()> {
        let marker = serde_json::to_string(cp).map_err(|_| Error::InvalidSession)?;
        let coverage: bool = db(self.conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM coverage WHERE sequence=1 AND directory IS NULL
             AND records=? AND end_of_directory=? AND checkpoint=?)
             AND (SELECT count(*) FROM directories)=0",
            params![meta.records, meta.end_of_directory, marker],
            |r| r.get(0),
        ))?;
        if !coverage {
            return Err(Error::InvalidSession);
        }
        self.check_diagnostics(1, meta.skipped)
    }

    /// Streams a single native batch into `StreamBatch` and verifies every row
    /// against this store in order, returning `(Checkpoint, compact_ids)` without
    /// allocating a full `Vec<Candidate>`.
    pub fn compare_stream(
        &self,
        start: &Checkpoint,
        meta: &StreamMeta<'_>,
        stop: &dyn Fn() -> bool,
        feed: impl FnOnce(&mut dyn FnMut(&Candidate) -> Result<()>) -> Result<()>,
    ) -> Result<(Checkpoint, Vec<[u8; 32]>)> {
        let mut stmt = db(self.conn.prepare_cached(
            "SELECT id,inode,raw_path,original_path,size,mtime,crtime,name_key,sequence,
             logical_start,length,physical_start,kind FROM candidates JOIN ranges USING(row_no)
             ORDER BY row_no",
        ))?;
        let mut rows = db(stmt.query([]))?;
        let mut stream = StreamBatch::start(start.clone(), meta.records, stop)?;
        let mut ids = Vec::new();
        ids.try_reserve_exact(meta.count)
            .map_err(|_| Error::Limit)?;
        feed(&mut |c| {
            if stop() {
                return Err(Error::Cancelled);
            }
            let row = db(rows.next())?.ok_or(Error::InvalidSession)?;
            if !row_matches(row, c, 1)? {
                return Err(Error::InvalidSession);
            }
            stream.push(c)?;
            ids.push(decode_id(&c.id)?);
            Ok(())
        })?;
        if db(rows.next())?.is_some() {
            return Err(Error::InvalidSession);
        }
        let cp = stream.finish(meta.skipped, meta.end_of_directory, meta.pending)?;
        if cp.candidates.checked_add(cp.remaining) != Some(self.config.limit) {
            return Err(Error::InvalidSession);
        }
        self.check_native_header(meta, &cp)?;
        Ok((cp, ids))
    }

    /// Streams a single native batch directly into SQLite and `StreamBatch` inside
    /// one atomic transaction, optionally verifying lockstep equivalence with a
    /// prior committed session for verified resume, without ever holding the full
    /// `Vec<Candidate>` in memory.
    pub fn commit_stream(
        &mut self,
        start: &Checkpoint,
        meta: &StreamMeta<'_>,
        prior: Option<(&Store, &Checkpoint)>,
        stop: &dyn Fn() -> bool,
        feed: impl FnOnce(&mut dyn FnMut(&Candidate) -> Result<()>) -> Result<()>,
    ) -> Result<(Checkpoint, Vec<[u8; 32]>)> {
        let tx = db(self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate))?;
        if checkpoint(&tx)?.is_some() {
            return Err(Error::InvalidSession);
        }
        db(tx.execute(
            "INSERT INTO coverage VALUES(1,NULL,?1,?2,'')",
            params![meta.records, meta.end_of_directory],
        ))?;
        let mut stream = StreamBatch::start(start.clone(), meta.records, stop)?;
        let mut ids = Vec::new();
        ids.try_reserve_exact(meta.count)
            .map_err(|_| Error::Limit)?;
        {
            let mut insert = db(tx.prepare_cached(
                "INSERT INTO candidates
                (id,sequence,inode,raw_path,original_path,name_key,size,mtime,crtime)
                VALUES (?1,1,?2,?3,?4,?5,?6,?7,?8)",
            ))?;
            let mut range = db(tx.prepare_cached("INSERT INTO ranges VALUES (?1,0,?2,NULL,?3)"))?;
            let mut prior_stmt = prior
                .map(|(old, _)| {
                    db(old.conn.prepare_cached(
                        "SELECT id,inode,raw_path,original_path,size,mtime,crtime,name_key,sequence,
                         logical_start,length,physical_start,kind FROM candidates JOIN ranges USING(row_no)
                         ORDER BY row_no",
                    ))
                })
                .transpose()?;
            let mut prior_rows = prior_stmt
                .as_mut()
                .map(|stmt| db(stmt.query([])))
                .transpose()?;
            feed(&mut |c| {
                if stop() {
                    return Err(Error::Cancelled);
                }
                if let Some(rows) = prior_rows.as_mut() {
                    let row = db(rows.next())?.ok_or(Error::InvalidSession)?;
                    if !row_matches(row, c, 1)? {
                        return Err(Error::InvalidSession);
                    }
                }
                stream.push(c)?;
                ids.push(decode_id(&c.id)?);
                let key = name_key(c);
                db(insert.execute(params![
                    c.id, c.inode, c.raw, c.path, key, c.size, c.mtime, c.crtime
                ]))?;
                db(range.execute(params![
                    tx.last_insert_rowid(),
                    c.size,
                    if c.size == 0 { "empty" } else { "logical_only" }
                ]))?;
                Ok(())
            })?;
            if let Some(rows) = prior_rows.as_mut()
                && db(rows.next())?.is_some()
            {
                return Err(Error::InvalidSession);
            }
        }
        let cp = stream.finish(meta.skipped, meta.end_of_directory, meta.pending)?;
        if cp.sequence != 1
            || cp.candidates != ids.len() as u64
            || cp.candidates.checked_add(cp.remaining) != Some(self.config.limit)
        {
            return Err(Error::InvalidSession);
        }
        if let Some((old, saved)) = prior {
            if *saved != cp {
                return Err(Error::InvalidSession);
            }
            old.check_native_header(meta, &cp)?;
        }
        let marker = serde_json::to_string(&cp).map_err(|_| Error::InvalidSession)?;
        db(tx.execute(
            "UPDATE coverage SET checkpoint=?1 WHERE sequence=1",
            [marker],
        ))?;
        for (reason, count) in meta.skipped {
            db(tx.execute(
                "INSERT INTO diagnostics VALUES(1,?1,?2)",
                params![reason, count],
            ))?;
        }
        #[cfg(feature = "r2-qa")]
        crate::cut("before_commit", 1);
        if stop() {
            return Err(Error::Cancelled);
        }
        db(tx.commit())?;
        #[cfg(feature = "r2-qa")]
        crate::cut("before_notify", 1);
        Ok((cp, ids))
    }

    pub fn candidates_where(
        &self,
        mut keep: impl FnMut(usize) -> bool,
    ) -> Result<(Vec<usize>, Vec<Candidate>)> {
        let mut stmt = db(self.conn.prepare_cached(
            "SELECT id,inode,raw_path,original_path,size,mtime,crtime FROM candidates ORDER BY row_no",
        ))?;
        let mut rows = db(stmt.query([]))?;
        let mut indices = Vec::new();
        let mut chosen = Vec::new();
        let mut i = 0usize;
        while let Some(row) = db(rows.next())? {
            if keep(i) {
                indices.push(i);
                chosen.push(db(candidate(row))?);
            }
            i += 1;
        }
        Ok((indices, chosen))
    }
    /// Verify the stored single-batch native session against the checkpoint's
    /// cryptographic digest while streaming rows from SQLite, returning only the
    /// requested rows without retaining the full candidate batch in memory.
    pub fn verify_native(
        &self,
        start: &Checkpoint,
        cp: &Checkpoint,
        expected_ids: &[[u8; 32]],
        wanted_rows: &[u32],
        stop: &dyn Fn() -> bool,
    ) -> Result<Vec<Candidate>> {
        use serde::ser::{Error as _, Serialize, SerializeSeq, SerializeStruct, Serializer};
        use sha2::Digest;
        use std::{
            cell::{Cell, RefCell},
            collections::{BTreeMap, HashMap},
            io::{BufWriter, Write},
        };

        if cp.sequence != 1 || cp.candidates != expected_ids.len() as u64 {
            return Err(Error::InvalidSession);
        }
        let end_of_directory = cp.complete && cp.pending == 0;
        let marker = serde_json::to_string(cp).map_err(|_| Error::InvalidSession)?;
        let coverage: bool = db(self.conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM coverage WHERE sequence=1 AND directory IS NULL
             AND records=? AND end_of_directory=? AND checkpoint=?)
             AND (SELECT count(*) FROM directories)=0
             AND (SELECT count(*) FROM candidates)=?
             AND (SELECT count(*) FROM ranges)=?",
            params![
                cp.records,
                end_of_directory,
                marker,
                cp.candidates,
                cp.candidates
            ],
            |r| r.get(0),
        ))?;
        if !coverage {
            return Err(Error::InvalidSession);
        }
        let mut skipped = BTreeMap::<String, u64>::new();
        {
            let mut diag = db(self.conn.prepare_cached(
                "SELECT reason,occurrences FROM diagnostics WHERE sequence=1 ORDER BY reason",
            ))?;
            let mut rows = db(diag.query([]))?;
            while let Some(row) = db(rows.next())? {
                skipped.insert(db(row.get(0))?, db(row.get(1))?);
            }
        }
        let mut want_map = HashMap::with_capacity(wanted_rows.len());
        for (pos, &row_no) in wanted_rows.iter().enumerate() {
            if want_map.insert(row_no, pos).is_some() {
                return Err(Error::InvalidSelection);
            }
        }
        let mut stmt = db(self.conn.prepare_cached(
            "SELECT id,inode,raw_path,original_path,size,mtime,crtime,name_key,sequence,
             logical_start,length,physical_start,kind FROM candidates JOIN ranges USING(row_no)
             WHERE row_no>0 AND row_no<=? ORDER BY row_no",
        ))?;
        let rows = db(stmt.query([cp.candidates]))?;

        struct StreamFiles<'a, 's> {
            rows: RefCell<rusqlite::Rows<'s>>,
            expected_ids: &'a [[u8; 32]],
            want: &'a HashMap<u32, usize>,
            picked: RefCell<Vec<Option<Candidate>>>,
            count: Cell<usize>,
            error: Cell<Option<Error>>,
            stop: &'a dyn Fn() -> bool,
        }
        impl Serialize for StreamFiles<'_, '_> {
            fn serialize<S: Serializer>(
                &self,
                serializer: S,
            ) -> std::result::Result<S::Ok, S::Error> {
                let mut seq = serializer.serialize_seq(Some(self.expected_ids.len()))?;
                let mut rows = self.rows.borrow_mut();
                let mut picked = self.picked.borrow_mut();
                let mut idx = 0usize;
                loop {
                    if idx.is_multiple_of(1024) && (self.stop)() {
                        self.error.set(Some(Error::Cancelled));
                        return Err(S::Error::custom("cancelled"));
                    }
                    let row = match db(rows.next()) {
                        Ok(Some(row)) => row,
                        Ok(None) => break,
                        Err(e) => {
                            self.error.set(Some(e));
                            return Err(S::Error::custom("db"));
                        }
                    };
                    let check = (|| -> Result<Candidate> {
                        let expected = self.expected_ids.get(idx).ok_or(Error::InvalidSession)?;
                        let c = db(candidate(row))?;
                        if decode_id(&c.id).ok().as_ref() != Some(expected)
                            || db(row.get::<_, String>(7))? != name_key(&c)
                            || db(row.get::<_, u64>(8))? != 1
                            || db(row.get::<_, u64>(9))? != 0
                            || db(row.get::<_, u64>(10))? != c.size
                            || db(row.get::<_, Option<u64>>(11))?.is_some()
                            || db(row.get::<_, String>(12))?
                                != if c.size == 0 { "empty" } else { "logical_only" }
                        {
                            return Err(Error::InvalidSession);
                        }
                        Ok(c)
                    })();
                    let c = match check {
                        Ok(c) => c,
                        Err(e) => {
                            self.error.set(Some(e));
                            return Err(S::Error::custom("invalid"));
                        }
                    };
                    seq.serialize_element(&c)?;
                    if let Some(&slot) = self.want.get(&(idx as u32 + 1)) {
                        picked[slot] = Some(c);
                    }
                    idx += 1;
                }
                self.count.set(idx);
                seq.end()
            }
        }
        struct StreamBatch<'a, 's> {
            records: u64,
            files: &'a StreamFiles<'a, 's>,
            skipped: &'a BTreeMap<String, u64>,
            end_of_directory: bool,
            pending: usize,
        }
        impl Serialize for StreamBatch<'_, '_> {
            fn serialize<S: Serializer>(
                &self,
                serializer: S,
            ) -> std::result::Result<S::Ok, S::Error> {
                let mut state = serializer.serialize_struct("Batch", 7)?;
                state.serialize_field("directory", &None::<u64>)?;
                state.serialize_field("records", &self.records)?;
                state.serialize_field("files", self.files)?;
                state.serialize_field("discovered", &[(); 0])?;
                state.serialize_field("skipped", self.skipped)?;
                state.serialize_field("end_of_directory", &self.end_of_directory)?;
                state.serialize_field("pending", &self.pending)?;
                state.end()
            }
        }

        let files = StreamFiles {
            rows: RefCell::new(rows),
            expected_ids,
            want: &want_map,
            picked: RefCell::new(vec![None; wanted_rows.len()]),
            count: Cell::new(0),
            error: Cell::new(None),
            stop,
        };
        let batch = StreamBatch {
            records: cp.records,
            files: &files,
            skipped: &skipped,
            end_of_directory,
            pending: cp.pending,
        };
        let mut sink = crate::checkpoint::BatchHash::new(stop);
        let mut writer = BufWriter::with_capacity(64 << 10, &mut sink);
        let ok =
            serde_json::to_writer(&mut writer, &(start, &batch)).is_ok() && writer.flush().is_ok();
        drop(writer);
        if let Some(err) = files.error.take() {
            return Err(err);
        }
        if sink.cancelled {
            return Err(Error::Cancelled);
        }
        if !ok
            || files.count.get() != expected_ids.len()
            || shihui_core::hex(&sink.hash.finalize()) != cp.digest
        {
            return Err(Error::InvalidSession);
        }
        files
            .picked
            .into_inner()
            .into_iter()
            .map(|c| c.ok_or(Error::InvalidSelection))
            .collect()
    }

    #[cfg(any(test, feature = "r2-qa"))]
    pub fn commit(&mut self, b: &Batch, cp: &Checkpoint) -> Result<()> {
        self.commit_until(b, cp, &|| false)
    }
    #[cfg(any(test, feature = "r2-qa"))]
    pub fn commit_until(
        &mut self,
        b: &Batch,
        cp: &Checkpoint,
        stop: &dyn Fn() -> bool,
    ) -> Result<()> {
        let tx = db(self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate))?;
        let prev = checkpoint(&tx)?;
        if cp.sequence != prev.as_ref().map_or(1, |p| p.sequence.saturating_add(1))
            || prev.as_ref().is_some_and(|p| p.complete)
            || prev
                .as_ref()
                .map_or(0, |p| p.candidates)
                .checked_add(b.files.len() as u64)
                != Some(cp.candidates)
            || cp.candidates.checked_add(cp.remaining) != Some(self.config.limit)
        {
            return Err(Error::InvalidSession);
        }
        let seq = cp.sequence;
        let marker = serde_json::to_string(cp).map_err(|_| Error::InvalidSession)?;
        db(tx.execute(
            "INSERT INTO coverage VALUES(?1,?2,?3,?4,?5)",
            params![seq, b.directory, b.records, b.end_of_directory, marker],
        ))?;
        {
            let mut insert = db(tx.prepare_cached(
                "INSERT INTO candidates
                (id,sequence,inode,raw_path,original_path,name_key,size,mtime,crtime)
                VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9)",
            ))?;
            let mut range = db(tx.prepare_cached("INSERT INTO ranges VALUES (?1,0,?2,NULL,?3)"))?;
            for c in &b.files {
                if stop() {
                    return Err(Error::Cancelled);
                }
                let key = name_key(c);
                db(insert.execute(params![
                    c.id, seq, c.inode, c.raw, c.path, key, c.size, c.mtime, c.crtime
                ]))?;
                db(range.execute(params![
                    tx.last_insert_rowid(),
                    c.size,
                    if c.size == 0 { "empty" } else { "logical_only" }
                ]))?;
            }
        }
        if !b.discovered.is_empty() {
            return Err(Error::InvalidSession);
        }
        if b.end_of_directory
            && let Some(record) = b.directory
            && db(tx.execute(
                "UPDATE directories SET finished=?1 WHERE record=?2 AND finished IS NULL",
                params![seq, record],
            ))? != 1
        {
            return Err(Error::InvalidSession);
        }
        for (reason, count) in &b.skipped {
            db(tx.execute(
                "INSERT INTO diagnostics VALUES(?1,?2,?3)",
                params![seq, reason, count],
            ))?;
        }
        #[cfg(feature = "r2-qa")]
        crate::cut("before_commit", seq);
        if stop() {
            return Err(Error::Cancelled);
        }
        db(tx.commit())?;
        #[cfg(feature = "r2-qa")]
        crate::cut("before_notify", seq);
        Ok(())
    }
}

// One snapshot per open, including when another process is committing. Use
// primary-key endpoints here, never a full candidate scan on the page path.
fn validate_progress(conn: &Connection, limit: u64) -> Result<()> {
    let cp = checkpoint(conn)?;
    let (seq, count, pending) = match cp {
        Some(p) => {
            if p.candidates.checked_add(p.remaining) != Some(limit)
                || p.complete != (p.pending == 0)
            {
                return Err(Error::InvalidSession);
            }
            (p.sequence, p.candidates, p.pending)
        }
        None => (0, 0, 0),
    };
    // The active root has no directories row. It counts as pending until
    // its final page, just like an unfinished child directory.
    let valid: bool = db(conn.query_row(
        "SELECT (SELECT count(*) FROM coverage)=?1
         AND (SELECT coalesce(max(row_no),0) FROM candidates)=?2
         AND (SELECT coalesce(max(row_no),0) FROM ranges)=?2
         AND (SELECT count(*) FROM directories WHERE finished IS NULL)
           + EXISTS(SELECT 1 FROM coverage WHERE sequence=?1 AND directory IS NULL
                    AND end_of_directory=0)=?3
         AND (SELECT count(*) FROM directories WHERE finished IS NOT NULL)
           = (SELECT count(*) FROM coverage WHERE directory IS NOT NULL AND end_of_directory=1)",
        params![seq, count, pending],
        |r| r.get(0),
    ))?;
    if !valid {
        return Err(Error::InvalidSession);
    }
    Ok(())
}

pub(crate) fn decode_id(id: &str) -> Result<[u8; 32]> {
    let bytes = id.as_bytes();
    if bytes.len() != 64 {
        return Err(Error::InvalidSelection);
    }
    let nibble = |b: u8| match b {
        b'0'..=b'9' => Ok(b - b'0'),
        b'a'..=b'f' => Ok(b - b'a' + 10),
        _ => Err(Error::InvalidSelection),
    };
    let mut out = [0u8; 32];
    for (dst, pair) in out.iter_mut().zip(bytes.as_chunks::<2>().0) {
        *dst = (nibble(pair[0])? << 4) | nibble(pair[1])?;
    }
    Ok(out)
}

// Match the desktop's residual label without treating it as an original path.
pub(super) fn residual_name(raw: &[u8]) -> Option<&str> {
    std::str::from_utf8(raw)
        .ok()?
        .rsplit(['/', '\\'])
        .next()
        .filter(|s| !s.is_empty() && s.len() <= 4096 && !s.contains('\0'))
}

pub fn name_key(c: &Candidate) -> String {
    c.path
        .as_deref()
        .and_then(|p| p.rsplit('/').next())
        .or_else(|| residual_name(&c.raw))
        .unwrap_or("")
        .to_lowercase()
}

pub fn checkpoint(conn: &Connection) -> Result<Option<Checkpoint>> {
    let saved: Option<(u64, String)> = db(conn
        .query_row(
            "SELECT sequence,checkpoint FROM coverage ORDER BY sequence DESC LIMIT 1",
            [],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .optional())?;
    saved
        .map(|(seq, raw)| {
            let cp: Checkpoint = serde_json::from_str(&raw).map_err(|_| Error::InvalidSession)?;
            if cp.sequence != seq || seq == 0 || !crate::commands::valid_id(&cp.digest) {
                return Err(Error::InvalidSession);
            }
            Ok(cp)
        })
        .transpose()
}

pub(crate) fn candidate(r: &rusqlite::Row<'_>) -> rusqlite::Result<Candidate> {
    Ok(Candidate {
        id: r.get(0)?,
        inode: r.get(1)?,
        raw: r.get(2)?,
        path: r.get(3)?,
        size: r.get(4)?,
        mtime: r.get(5)?,
        crtime: r.get(6)?,
    })
}

#[cfg(all(test, feature = "r2-qa"))]
mod tests {
    use super::*;
    use crate::{checkpoint::digest, synthetic};

    #[test]
    fn residual_search_keys_use_only_bounded_utf8_basenames() {
        let mut c = synthetic::candidate(0);
        c.raw = b"lost\\dir/Observed.TXT".to_vec();
        c.path = Some("/known/Original.TXT".into());
        assert_eq!(name_key(&c), "original.txt");
        c.path = None;
        assert_eq!(name_key(&c), "observed.txt");
        assert_eq!(residual_name(b"dir\\?ILE.TXT"), Some("?ILE.TXT"));
        for raw in [b"".as_slice(), b"dir/", b"\xff", b"a\0b", &[b'a'; 4097]] {
            assert!(residual_name(raw).is_none());
        }
        assert!(residual_name(&[b'a'; 4096]).is_some());
    }

    #[cfg(windows)]
    #[test]
    fn long_unicode_session_supports_wal_and_reopen() {
        let root = std::env::temp_dir().join(format!("r10-path-{}", std::process::id()));
        std::fs::create_dir(&root).unwrap();
        let mut dir = root.clone();
        for _ in 0..4 {
            dir.push("冬日相片恢复".repeat(18));
            std::fs::create_dir(&dir).unwrap();
        }
        let path = dir.join("会话");
        let config = Config {
            algorithm: "d3-synthetic-v1".into(),
            capture: None,
            path: "synthetic".into(),
            sha256: digest(&synthetic::SEED).unwrap(),
            size: 0,
            sector: 0,
            offset: 0,
            limit: 513,
            code_page: 65001,
        };
        let result = (|| -> Result<()> {
            let writer = Store::create(Output::prepare(&path)?, &config)?;
            let reader = Store::open(&path, false)?;
            assert_eq!(reader.identity, writer.identity);
            drop((reader, writer));
            assert_eq!(Store::open(&path, true)?.config, config);
            Ok(())
        })();
        std::fs::remove_dir_all(&root).unwrap();
        result.unwrap();
    }

    #[test]
    fn failed_batch_keeps_previous_checkpoint_and_can_be_retried() {
        let path = std::env::temp_dir().join(format!("r2-rollback-{}", std::process::id()));
        let config = Config {
            algorithm: "d3-synthetic-v1".into(),
            capture: None,
            path: "synthetic".into(),
            sha256: digest(&synthetic::SEED).unwrap(),
            size: 0,
            sector: 0,
            offset: 0,
            limit: 513,
            code_page: 65001,
        };
        let mut store = Store::create(Output::prepare(&path).unwrap(), &config).unwrap();
        let start = Checkpoint {
            sequence: 0,
            records: 0,
            candidates: 0,
            remaining: config.limit,
            pending: 1,
            complete: false,
            digest: digest(&config).unwrap(),
        };
        let first = Batch {
            files: vec![synthetic::candidate(0)],
            records: 1,
            pending: 1,
            ..Batch::default()
        };
        let saved = start.advance(&first, &|| false).unwrap();
        store.commit(&first, &saved).unwrap();
        let mut second = Batch {
            files: (1..=512).map(synthetic::candidate).collect(),
            records: 512,
            end_of_directory: true,
            ..Batch::default()
        };
        // An ID conflict after writing some candidates must roll the entire batch back.
        second.files[4] = synthetic::candidate(0);
        let bad = saved.advance(&second, &|| false).unwrap();
        assert_eq!(store.commit(&second, &bad), Err(Error::InvalidSession));
        assert_eq!(store.checkpoint().unwrap().as_ref(), Some(&saved));
        second.files[4] = synthetic::candidate(5);
        let end = saved.advance(&second, &|| false).unwrap();

        // Mid-insert and just before COMMIT must leave the previous snapshot intact.
        for cutoff in [4, second.files.len()] {
            let calls = std::cell::Cell::new(0);
            let stop = || {
                let n = calls.get();
                calls.set(n + 1);
                n == cutoff
            };
            assert_eq!(
                store.commit_until(&second, &end, &stop),
                Err(Error::Cancelled)
            );
            assert_eq!(store.checkpoint().unwrap().as_ref(), Some(&saved));
            store.compare(&first, &saved).unwrap();
        }

        // SQLite clamps this limit to the current file size. Force SQLITE_FULL
        // on this connection only, without filling the host volume.
        store.conn.execute_batch("PRAGMA max_page_count=1").unwrap();
        assert_eq!(store.commit(&second, &end), Err(Error::Output));
        drop(store);
        let mut store = Store::open(&path, true).unwrap();
        assert_eq!(store.checkpoint().unwrap().as_ref(), Some(&saved));
        store.compare(&first, &saved).unwrap();
        store.commit(&second, &end).unwrap();
        assert_eq!(store.commit(&second, &end), Err(Error::InvalidSession));
        drop(store);
        let store = Store::open(&path, false).unwrap();
        assert_eq!(store.checkpoint().unwrap().as_ref(), Some(&end));
        store.compare(&second, &end).unwrap();
        drop(store);
        for file in [DB, LOCK, "session.sqlite3-shm", "session.sqlite3-wal"] {
            if path.join(file).exists() {
                std::fs::remove_file(path.join(file)).unwrap();
            }
        }
        std::fs::remove_dir(path).unwrap();
    }

    #[test]
    fn streaming_native_verification_matches_checkpoint_and_catches_tampering() {
        let path = std::env::temp_dir().join(format!("r10-stream-verify-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&path);
        let config = Config {
            algorithm: crate::native::ALGORITHM.into(),
            capture: None,
            path: "synthetic".into(),
            sha256: digest(&synthetic::SEED).unwrap(),
            size: 0,
            sector: 512,
            offset: 0,
            limit: 16,
            code_page: 65001,
        };
        let mut store = Store::create(Output::prepare(&path).unwrap(), &config).unwrap();
        let start = Checkpoint {
            sequence: 0,
            records: 0,
            candidates: 0,
            remaining: config.limit,
            pending: 1,
            complete: false,
            digest: digest(&config).unwrap(),
        };
        let mut batch = Batch {
            records: 5,
            end_of_directory: true,
            pending: 0,
            ..Batch::default()
        };
        batch.skipped.insert("invalid_record", 2);
        for i in 0..3 {
            batch.files.push(synthetic::candidate(i));
        }
        let cp = start.advance(&batch, &|| false).unwrap();
        let ids = batch
            .files
            .iter()
            .map(|c| decode_id(&c.id).unwrap())
            .collect::<Vec<_>>();
        store.commit(&batch, &cp).unwrap();
        let picked = store
            .verify_native(&start, &cp, &ids, &[3, 1], &|| false)
            .unwrap();
        assert_eq!(picked, [batch.files[2].clone(), batch.files[0].clone()]);
        assert_eq!(
            store.verify_native(&start, &cp, &ids, &[1], &|| true),
            Err(Error::Cancelled)
        );
        store
            .conn
            .execute(
                "UPDATE candidates SET original_path='/tampered.txt' WHERE row_no=2",
                [],
            )
            .unwrap();
        assert_eq!(
            store.verify_native(&start, &cp, &ids, &[1], &|| false),
            Err(Error::InvalidSession)
        );
        drop(store);
        let _ = std::fs::remove_dir_all(&path);
    }
}
