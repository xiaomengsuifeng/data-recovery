//! Only the worker touches SQLite. Fetch at most one page plus one look-ahead row.
use crate::{
    Candidate,
    commands::{Browse, Query, Sort, valid_id, validate_ids},
    store::{Store, candidate, checkpoint, db, residual_name},
};
use rusqlite::{OptionalExtension, TransactionBehavior, params_from_iter, types::Value as Sql};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use shihui_core::{Error, Result, hex};

impl Store {
    pub fn browse(&mut self, request: Browse) -> Result<Value> {
        match request {
            Browse::Query { query } => self.page(query),
            Browse::Select { ids } => self.select(&ids),
        }
    }

    fn select(&mut self, ids: &[String]) -> Result<Value> {
        validate_ids(ids)?;
        let tx = db(self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate))?;
        db(tx.execute("DELETE FROM selection", []))?;
        {
            let mut stmt = db(tx.prepare_cached(
                "INSERT INTO selection SELECT row_no FROM candidates WHERE id=?1",
            ))?;
            for id in ids {
                if db(stmt.execute([id]))? != 1 {
                    return Err(Error::InvalidSelection);
                }
            }
        }
        db(tx.execute(
            "UPDATE session SET selection_generation=selection_generation+1",
            [],
        ))?;
        db(tx.commit())?;
        Ok(json!({"selected":ids.len()}))
    }

    fn page(&mut self, mut query: Query) -> Result<Value> {
        query.validate()?;
        let after = query.after.take();
        let tx = db(self.conn.transaction())?;
        let state = checkpoint(&tx)?;
        let generation: u64 = if query.selected {
            db(tx.query_row("SELECT selection_generation FROM session", [], |r| r.get(0)))?
        } else {
            0
        };
        let scope = serde_json::to_vec(&(&self.identity, &state, generation, &query))
            .map_err(|_| Error::Protocol)?;
        let cursor = |id: &str| {
            let hash = Sha256::new()
                .chain_update(&scope)
                .chain_update(id)
                .finalize();
            format!("{}.{}", id, hex(&hash))
        };
        let (key, index) = match query.sort {
            Sort::Name => ("name_key", "by_name"),
            Sort::Size => ("size", "by_size"),
        };
        let (order, comparison) = if query.desc {
            ("DESC", "<")
        } else {
            ("ASC", ">")
        };
        let mut filters = Vec::new();
        let mut values = Vec::<Sql>::new();
        if let Some(token) = after {
            let (id, _) = token.split_once('.').ok_or(Error::StaleCursor)?;
            if !valid_id(id) || token != cursor(id) {
                return Err(Error::StaleCursor);
            }
            let last: Sql = db(tx
                .query_row(
                    &format!("SELECT {key} FROM candidates WHERE id=?"),
                    [id],
                    |r| r.get(0),
                )
                .optional())?
            .ok_or(Error::StaleCursor)?;
            filters.push(format!("({key},id) {comparison} (?,?)"));
            values.extend([last, id.to_owned().into()]);
        }
        if let Some(prefix) = query.prefix {
            // Binary UTF-8 order: 0xff sorts above any valid continuation.
            let lower = prefix.to_lowercase();
            let mut high = lower.as_bytes().to_vec();
            high.push(255);
            filters.push("name_key >= ? AND name_key < CAST(? AS TEXT)".into());
            values.extend([lower.into(), high.into()]);
        }
        if let Some(search) = query.contains {
            filters.push("instr(name_key,?)>0".into());
            values.push(search.to_lowercase().into());
        }
        if query.selected {
            filters.push("row_no IN (SELECT row_no FROM selection)".into());
        }
        let conditions = if filters.is_empty() {
            String::new()
        } else {
            format!("WHERE {}", filters.join(" AND "))
        };
        let hint = if query.selected {
            String::new()
        } else {
            format!("INDEXED BY {index}")
        };
        // All fragments are fixed here, never taken from the caller.
        let sql = format!(
            "SELECT id,original_path,size,mtime,crtime,row_no IN (SELECT row_no FROM selection),raw_path
            FROM candidates {hint} {conditions} ORDER BY {key} {order}, id {order} LIMIT ?"
        );
        values.push(i64::from(query.limit + 1).into());
        let mut page = Vec::with_capacity(query.limit as usize);
        let mut next = None;
        {
            let mut stmt = db(tx.prepare_cached(&sql))?;
            let mut rows = db(stmt.query(params_from_iter(values)))?;
            let mut last = String::new();
            let mut bytes = 0;
            while let Some(r) = db(rows.next())? {
                if page.len() == query.limit as usize || bytes >= 768 * 1024 {
                    next = Some(cursor(&last));
                    break;
                }
                last = db(r.get(0))?;
                let path: Option<String> = db(r.get(1))?;
                if !valid_id(&last) || path.as_ref().is_some_and(|s| s.len() > 4096) {
                    return Err(Error::InvalidSession);
                }
                bytes += path.as_ref().map_or(0, |p| p.len() * 6) + 256;
                let mut row = json!({"id":last,"original_path":path,"size":db(r.get::<_,u64>(2))?,
                    "mtime":db(r.get::<_,i64>(3))?,"crtime":db(r.get::<_,i64>(4))?,
                    "selected":db(r.get::<_,bool>(5))?});
                if path.is_none() {
                    let raw = db(r.get_ref(6))?
                        .as_blob()
                        .map_err(|_| Error::InvalidSession)?;
                    if let Some(name) = residual_name(raw) {
                        bytes += name.len() * 6;
                        row["residual_name"] = json!(name);
                    }
                }
                page.push(row);
            }
        }
        db(tx.commit())?;
        Ok(json!({"rows":page,"after":next,"progress":state}))
    }

    /// Called inside the read snapshot that verified the candidate rows.
    pub fn chosen(&self, ids: &[String], selected: bool) -> Result<Vec<Candidate>> {
        if selected && !ids.is_empty() {
            return Err(Error::InvalidSelection);
        }
        if !ids.is_empty() {
            validate_ids(ids)?;
        }
        let columns = "SELECT id,inode,raw_path,original_path,size,mtime,crtime FROM candidates";
        let mut picked = Vec::new();
        if ids.is_empty() {
            let filter = if selected {
                " WHERE row_no IN (SELECT row_no FROM selection)"
            } else {
                ""
            };
            let mut stmt = db(self.conn.prepare(&format!("{columns}{filter}")))?;
            let rows = db(stmt.query_map([], candidate))?;
            for row in rows {
                picked.push(db(row)?);
            }
        } else {
            let mut stmt = db(self.conn.prepare(&format!("{columns} WHERE id=?1")))?;
            for id in ids {
                picked.push(
                    db(stmt.query_row([id], candidate).optional())?
                        .ok_or(Error::InvalidSelection)?,
                );
            }
        }
        if picked.is_empty() {
            return Err(Error::InvalidSelection);
        }
        Ok(picked)
    }
}
