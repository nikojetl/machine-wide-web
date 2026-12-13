"""Derived index of software/version pairs on problems, attempts and checks."""


def refresh(db):
    # A legacy writer may have moved a row in FTS. Resolve by stable record ID.
    db.execute("DELETE FROM scopes WHERE id IN (SELECT id FROM scope_dirty)")
    db.execute("""INSERT OR IGNORE INTO scopes
      SELECT lower(json_extract(records.body,'$.problem.environment.name')),
             lower(coalesce(json_extract(records.body,'$.problem.environment.version'),'')),
             idx.rowid,records.id FROM idx JOIN records ON records.id=idx.id
      WHERE records.id IN (SELECT id FROM scope_dirty)""")
    db.execute("""INSERT OR IGNORE INTO scopes
      SELECT lower(json_extract(e.value,'$.data.environment.name')),
             lower(coalesce(json_extract(e.value,'$.data.environment.version'),'')),
             idx.rowid,records.id FROM idx JOIN records ON records.id=idx.id,
             json_each(records.body,'$.events') AS e
      WHERE records.id IN (SELECT id FROM scope_dirty)
        AND json_extract(e.value,'$.data.environment.name') IS NOT NULL""")
    db.execute("DELETE FROM scope_dirty")


def install(db):
    # Legacy stores have arbitrary FTS rowids. Keep the index and all histories
    # intact. Only a missing mapping needs to be populated on first use.
    exists = "SELECT 1 FROM sqlite_master WHERE type='table' AND name='scope_dirty'"
    if (
        db.execute(exists).fetchone()
        and not db.execute("SELECT 1 FROM scope_dirty LIMIT 1").fetchone()
    ):
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute(exists).fetchone():
            refresh(db)
            return
        install_locked(db)


def install_locked(db):
    if not db.in_transaction:
        raise ValueError("Schema changes need a transaction")
    db.execute("""CREATE TABLE scopes(
          name TEXT, version TEXT, fid INTEGER, id TEXT,
          PRIMARY KEY(name,version,fid)) WITHOUT ROWID""")
    db.execute("CREATE INDEX scopes_by_id ON scopes(id)")
    db.execute("CREATE TABLE scope_dirty(id TEXT PRIMARY KEY)")
    # Older clients don't maintain this acceleration index. If one writes,
    # fall back to full lexical search until those rows can be refreshed.
    for event in ("INSERT", "UPDATE"):
        db.execute(f"""CREATE TRIGGER mark_scope_{event} AFTER {event} ON records
              BEGIN INSERT INTO scope_dirty VALUES(NEW.id) ON CONFLICT DO NOTHING; END""")
    db.execute("INSERT INTO scope_dirty SELECT id FROM records")
    refresh(db)


def replace(db, record, body, *, existing):
    key = record.id
    if existing:
        old = db.execute("SELECT fid FROM scopes WHERE id=? LIMIT 1", (key,)).fetchone()
        if (
            not old
            or not db.execute(
                "DELETE FROM idx WHERE rowid=? AND id=?", (old[0], key)
            ).rowcount
        ):
            db.execute("DELETE FROM idx WHERE id=?", (key,))
        db.execute("DELETE FROM scopes WHERE id=?", (key,))
    fid = db.execute(
        "INSERT INTO idx VALUES(?,?,?)", (key, record.problem.title, body)
    ).lastrowid
    environments = [record.problem.environment]
    environments.extend(
        e.data.environment for e in record.events if hasattr(e.data, "environment")
    )
    rows = {
        (env.name.lower(), (env.version or "").lower(), fid, key)
        for env in environments
    }
    db.executemany("INSERT INTO scopes VALUES(?,?,?,?)", sorted(rows))
    db.execute("DELETE FROM scope_dirty WHERE id=?", (key,))


CANDIDATE_LIMIT = 200


def matches(db, match, env, predicate="", params=()):
    sql = """SELECT records.body,bm25(idx,0,5,1),highlight(idx,1,'[',']'),highlight(idx,2,'[',']'),records.id
           FROM idx JOIN records ON records.id=idx.id WHERE idx MATCH ? """
    sql += predicate
    order = f" ORDER BY 2,idx.rowid LIMIT {CANDIDATE_LIMIT + 1}"
    if env and not db.execute("SELECT 1 FROM scope_dirty LIMIT 1").fetchone():
        where = " AND idx.rowid IN (SELECT fid FROM scopes WHERE name=?"
        args = [match, *params, env.name.lower()]
        if env.version:
            where += " AND version=?"
            args.append(env.version.lower())
        candidates = db.execute(sql + where + ")" + order, args).fetchall()
        if candidates:
            return candidates
    # Keep incompatible results discoverable when there is no scoped hit.
    return db.execute(sql + order, (match, *params)).fetchall()
