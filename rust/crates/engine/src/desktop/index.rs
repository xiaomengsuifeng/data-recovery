//! The engine owns the display permutation and marks. Invalidate on external
//! commits rather than pinning a read transaction across page requests.
//! Only one page of display strings crosses the process boundary at a time.
use crate::{
    MAX_CANDIDATES, native,
    store::{Store, db},
};
use serde_json::{Value, json};
use shihui_core::{Error, Result};
use shihui_protocol::desktop::{Filter, Selection};
use std::{
    collections::HashSet,
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};

struct Item<'a> {
    path: Option<&'a str>,
    raw: &'a str,
    size: u64,
    mtime: i64,
}
impl Item<'_> {
    fn rank(&self) -> usize {
        if self.path.is_some_and(|p| !p.is_empty()) {
            0
        } else if !self.raw.is_empty() {
            1
        } else if self.size > 0 {
            2
        } else {
            3
        }
    }
    fn label(&self) -> &str {
        self.path.filter(|p| !p.is_empty()).unwrap_or(self.raw)
    }
    fn matches(&self, f: &Filter, now: i64, marked: bool) -> bool {
        let rank = self.rank();
        match f.group {
            0 => (),
            1..=4 if f.group as usize == rank + 1 => (),
            5 if marked => (),
            _ => return false,
        }
        match f.size {
            0 => (),
            1 if self.size == 0 => (),
            2 if (1..1 << 20).contains(&self.size) => (),
            3 if (1 << 20..100 << 20).contains(&self.size) => (),
            4 if self.size >= 100 << 20 => (),
            _ => return false,
        }
        match f.age {
            0 => (),
            1 if self.mtime == 0 => (),
            2..=4
                if self.mtime > 0
                    && self.mtime <= now
                    && self.mtime >= now - [1, 7, 30][f.age as usize - 2] * 86400 => {}
            5 if self.mtime > 0 => (),
            _ => return false,
        }
        if f.category == 0 && f.text.is_empty() && f.directory.is_empty() {
            return true;
        }
        let label = self.label();
        let normalized;
        let path = if label.contains('\\') {
            normalized = label.replace('\\', "/").to_lowercase();
            normalized.as_str()
        } else if label
            .bytes()
            .any(|b| !b.is_ascii() || b.is_ascii_uppercase())
        {
            normalized = label.to_lowercase();
            normalized.as_str()
        } else {
            label
        };
        let (folder, name) = path.rsplit_once('/').unwrap_or(("", path));
        if !f.directory.is_empty()
            && (rank != 0
                || !(folder == f.directory
                    || folder
                        .strip_prefix(&f.directory)
                        .is_some_and(|s| s.starts_with('/'))))
        {
            return false;
        }
        let found = if f.prefix {
            name.starts_with(&f.text)
        } else {
            path.contains(&f.text)
        };
        if !found {
            return false;
        }
        let extension = name.rsplit_once('.').map_or("", |p| p.1);
        let category = match extension {
            "png" | "jpg" | "jpeg" | "bmp" | "gif" | "webp" | "heic" | "tif" | "tiff" => 1,
            "txt" | "md" | "csv" | "pdf" | "doc" | "docx" | "xls" | "xlsx" | "ppt" | "pptx"
            | "odt" => 2,
            "mp4" | "mkv" | "avi" | "mov" | "wav" | "mp3" | "flac" => 3,
            "zip" | "7z" | "rar" | "gz" | "tar" => 4,
            _ => 5,
        };
        f.category == 0 || f.category == category
    }
    fn show(&self, row: u32, id: &str, marked: bool) -> Value {
        let label = self.label();
        let clean = |c: char| if c.is_control() { '�' } else { c };
        let mut chars = label.chars();
        let mut path = chars.by_ref().take(900).map(clean).collect::<String>();
        if chars.next().is_some() {
            path.push('…')
        }
        let name = label
            .rsplit(['/', '\\'])
            .next()
            .unwrap_or("")
            .chars()
            .take(255)
            .map(clean)
            .collect::<String>();
        json!({"row":row,"id":id,"path":path,"name":name,"rank":self.rank(),"size":self.size,"mtime":self.mtime,"marked":marked})
    }
}
pub(super) fn interim(total: usize, head: &[crate::Candidate]) -> Value {
    let rows = head
        .iter()
        .take(100)
        .map(|c| {
            Item {
                path: c.path.as_deref(),
                raw: std::str::from_utf8(&c.raw).unwrap_or(""),
                size: c.size,
                mtime: c.mtime,
            }
            .show(0, "", false)
        })
        .collect::<Vec<_>>();
    json!({"provisional":total,"rows":rows})
}

pub(super) struct View {
    source: Store,
    version: i64,
    total: u32,
    order: Vec<u32>,
    positions: Vec<u32>,
    marked: HashSet<u32>,
    filter: Option<Filter>,
    pub info: Value,
}

fn item<'a>(r: &'a rusqlite::Row<'_>) -> Result<Item<'a>> {
    let path = db(r.get_ref(1))?
        .as_str_or_null()
        .map_err(|_| Error::InvalidSession)?;
    let bytes = db(r.get_ref(2))?
        .as_blob()
        .map_err(|_| Error::InvalidSession)?;
    Ok(Item {
        path,
        raw: std::str::from_utf8(bytes).unwrap_or(""),
        size: db(r.get(3))?,
        mtime: db(r.get(4))?,
    })
}
const COLUMNS: &str = "row_no,original_path,raw_path,size,mtime,id";
fn version(s: &Store) -> Result<i64> {
    db(s.conn.query_row("PRAGMA data_version", [], |r| r.get(0)))
}
impl View {
    fn unchanged(&self) -> Result<()> {
        if version(&self.source)? != self.version {
            return Err(Error::InvalidSession);
        }
        Ok(())
    }
    pub fn open(path: &Path) -> Result<Self> {
        let s = Store::open(path, false)?;
        let generation = version(&s)?;
        let cp = s.checkpoint()?.ok_or(Error::InvalidSession)?;
        let mut info = json!({"partial":!cp.complete});
        if s.config.algorithm == native::ALGORITHM {
            let receipt: Value = native::read(&s.dir, "session.json", 1 << 20)?;
            if receipt["schema_version"] != 2
                || receipt["candidate_count"] != cp.candidates
                || receipt["source"] != json!(s.config)
            {
                return Err(Error::InvalidSession);
            }
            info["full"] = receipt["options"]["full"].clone();
            if !receipt["warnings"].is_array()
                || receipt["options"]["image"] != json!(s.config.path)
            {
                return Err(Error::InvalidSession);
            }
            info["quick"] = json!(
                receipt["options"]["full"] != true
                    && !receipt["warnings"]
                        .as_array()
                        .is_some_and(|a| a.iter().any(|s| s == "incomplete_directory_traversal"))
            );
            info["options"] = receipt["options"].clone();
        } else if !crate::is_fixture(&s.config) {
            return Err(Error::Version);
        }
        let total = cp.candidates;
        if total > MAX_CANDIDATES {
            return Err(Error::InvalidSession);
        }
        Ok(Self {
            source: s,
            version: generation,
            total: total as u32,
            order: vec![],
            positions: vec![0; total as usize + 1],
            marked: HashSet::new(),
            filter: None,
            info,
        })
    }
    pub fn store(&self) -> Result<&Store> {
        self.unchanged()?;
        if self.source.config.algorithm != native::ALGORITHM {
            return Err(Error::Unsupported);
        }
        Ok(&self.source)
    }
    fn rebuild(&mut self, mut f: Filter, stop: native::Stop) -> Result<()> {
        if f.sort > 5
            || f.group > 5
            || f.size > 4
            || f.age > 5
            || f.category > 5
            || f.text.len() > 4096
            || f.directory.len() > 4096
        {
            return Err(Error::Protocol);
        }
        f.text = f.text.replace('\\', "/").to_lowercase();
        f.directory = f
            .directory
            .replace('\\', "/")
            .trim_end_matches('/')
            .to_lowercase();
        if self.filter.as_ref() == Some(&f) {
            return Ok(());
        }
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(|_| Error::Io)?
            .as_secs() as i64;
        // Reading all payload columns in name/size order turns an index walk
        // into a million random table lookups. Qualify in physical order,
        // then walk just the covering index, retaining only matching rowids.
        let indexed = matches!(f.sort, 1..=3);
        let filtered = f
            != Filter {
                sort: f.sort,
                ..Default::default()
            };
        let mut matches = if indexed && filtered {
            vec![false; self.total as usize + 1]
        } else {
            vec![]
        };
        let mut groups: [Vec<u32>; 4] = Default::default();
        let mut visit = |n: u32, i: Item<'_>| -> Result<()> {
            if n == 0 || n > self.total {
                return Err(Error::InvalidSession);
            }
            if n.is_multiple_of(1024) && stop() {
                return Err(Error::Cancelled);
            }
            if i.matches(&f, now, self.marked.contains(&n)) {
                if indexed {
                    matches[n as usize] = true;
                } else {
                    groups[if f.sort == 0 { i.rank() } else { 0 }].push(n);
                }
            }
            Ok(())
        };
        let s = &self.source;
        if !indexed || filtered {
            let order = if f.sort == 4 {
                "mtime DESC,id"
            } else {
                "row_no"
            };
            let mut query = db(s.conn.prepare(&format!(
                "SELECT {COLUMNS} FROM candidates ORDER BY {order}"
            )))?;
            let mut rows = db(query.query([]))?;
            while let Some(r) = db(rows.next())? {
                visit(db(r.get(0))?, item(r)?)?
            }
        }
        if indexed {
            let order = ["name_key,id", "size,id", "size DESC,id DESC"][f.sort as usize - 1];
            let mut query = db(s
                .conn
                .prepare(&format!("SELECT row_no FROM candidates ORDER BY {order}")))?;
            let mut rows = db(query.query([]))?;
            while let Some(r) = db(rows.next())? {
                let n: u32 = db(r.get(0))?;
                if n == 0 || n > self.total {
                    return Err(Error::InvalidSession);
                }
                if n.is_multiple_of(1024) && stop() {
                    return Err(Error::Cancelled);
                }
                if !filtered || matches[n as usize] {
                    groups[0].push(n)
                }
            }
        }
        self.order.clear();
        for g in groups {
            self.order.extend(g);
        }
        self.reindex();
        self.filter = Some(f);
        Ok(())
    }
    fn reindex(&mut self) {
        self.positions.fill(0);
        for (i, &row) in self.order.iter().enumerate() {
            self.positions[row as usize] = i as u32 + 1;
        }
    }
    fn position(&self, row: u32) -> Option<usize> {
        self.positions
            .get(row as usize)?
            .checked_sub(1)
            .map(|i| i as usize)
    }
    fn with_item(
        &self,
        n: u32,
        visit: impl FnOnce(&str, Item<'_>) -> Result<Value>,
    ) -> Result<Value> {
        if n == 0 || n > self.total {
            return Err(Error::InvalidSelection);
        }
        let s = &self.source;
        let mut q = db(s.conn.prepare_cached(
            "SELECT row_no,original_path,raw_path,size,mtime,id FROM candidates WHERE row_no=?",
        ))?;
        let mut rows = db(q.query([n]))?;
        let r = db(rows.next())?.ok_or(Error::InvalidSelection)?;
        let id: String = db(r.get(5))?;
        if !crate::commands::valid_id(&id) {
            return Err(Error::InvalidSession);
        }
        visit(&id, item(r)?)
    }
    fn row(&self, n: u32) -> Result<Value> {
        self.with_item(n, |id, c| Ok(c.show(n, id, self.marked.contains(&n))))
    }
    // Get one unabridged label, never 100 per page. An observed path is
    // usable for identification only and must not become an original path.
    pub fn location(&self, n: u32) -> Result<Value> {
        let result = self.with_item(n, |id, c| {
            let original = c.path.filter(|p| !p.is_empty());
            let path = original.unwrap_or(c.raw);
            if path.len() > 128 * 1024 || path.contains('\0') {
                return Err(Error::InvalidRecord);
            }
            Ok(json!({"row":n,"id":id,"path":path,"original":original.is_some()}))
        })?;
        self.unchanged()?;
        Ok(result)
    }
    pub fn page(
        &mut self,
        f: Filter,
        start: u32,
        focus: Option<u32>,
        stop: native::Stop,
    ) -> Result<Value> {
        self.unchanged()?;
        self.rebuild(f, stop)?;
        let position = focus.and_then(|n| self.position(n));
        let count = self.order.len();
        let start = position
            .unwrap_or(start as usize)
            .min(count.saturating_sub(1))
            / 100
            * 100;
        let rows = self.order[start..]
            .iter()
            .take(100)
            .map(|&n| self.row(n))
            .collect::<Result<Vec<_>>>()?;
        self.unchanged()?;
        Ok(
            json!({"rows":rows,"total":self.total,"count":count,"start":start,"focus":position,"selected":self.marked.len()}),
        )
    }
    pub fn select(&mut self, mode: Selection, start: u32, stop: native::Stop) -> Result<Value> {
        self.unchanged()?;
        let f = self.filter.clone().ok_or(Error::InvalidSelection)?;
        match mode {
            Selection::Toggle(n) => {
                if self.position(n).is_none() {
                    return Err(Error::InvalidSelection);
                }
                if !self.marked.remove(&n) {
                    self.marked.insert(n);
                }
            }
            Selection::All => self.marked.extend(self.order.iter().copied()),
            Selection::Clear => self.marked.clear(),
        }
        if f.group == 5 {
            // Within this filter every visible row was already marked.
            self.order.retain(|n| self.marked.contains(n));
            self.reindex();
            // The change has already been applied. Never return a cancelled
            // refresh with a different marked set than the caller displays.
            return self.page(f, start, None, &|| false);
        }
        self.page(f, start, None, stop)
    }
    pub fn id(&self, n: u32) -> Result<String> {
        let id = db(self.store()?.conn.query_row(
            "SELECT id FROM candidates WHERE row_no=?",
            [n],
            |r| r.get(0),
        ))?;
        self.unchanged()?;
        Ok(id)
    }
    pub fn ids(&self, stop: native::Stop) -> Result<(Vec<u32>, Vec<String>)> {
        if self.marked.is_empty() {
            return Err(Error::InvalidSelection);
        }
        let mut out = Vec::with_capacity(self.marked.len());
        let mut numbers = Vec::with_capacity(self.marked.len());
        if self.marked.len() <= self.total as usize / 16 {
            numbers.extend(self.marked.iter().copied());
            numbers.sort_unstable();
            let mut q = db(self
                .store()?
                .conn
                .prepare_cached("SELECT id FROM candidates WHERE row_no=?"))?;
            for &n in &numbers {
                if stop() {
                    return Err(Error::Cancelled);
                }
                out.push(db(q.query_row([n], |r| r.get(0)))?);
            }
            self.unchanged()?;
            return Ok((numbers, out));
        }
        let mut q = db(self
            .store()?
            .conn
            .prepare("SELECT row_no,id FROM candidates ORDER BY row_no"))?;
        let mut rows = db(q.query([]))?;
        while let Some(r) = db(rows.next())? {
            if stop() {
                return Err(Error::Cancelled);
            }
            let n = db(r.get::<_, u32>(0))?;
            if self.marked.contains(&n) {
                numbers.push(n);
                out.push(db(r.get(1))?)
            }
        }
        if out.len() != self.marked.len() {
            return Err(Error::InvalidSelection);
        }
        self.unchanged()?;
        Ok((numbers, out))
    }
}

#[cfg(test)]
mod tests;
