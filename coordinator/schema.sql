PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS projects (
  digest TEXT PRIMARY KEY, repository_id INTEGER, repo TEXT, base TEXT, version TEXT, policy TEXT
);
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY, project TEXT REFERENCES projects, issue INTEGER, base TEXT, scope TEXT,
  scope_version INTEGER, actor TEXT, state TEXT, version INTEGER, attempt TEXT, candidate TEXT,
  proof TEXT, pr INTEGER, merge_sha TEXT, reason TEXT, owner TEXT, resume TEXT, created INTEGER, updated INTEGER
);
CREATE TABLE IF NOT EXISTS attempts (
  id TEXT PRIMARY KEY, run TEXT UNIQUE, task TEXT REFERENCES tasks, base TEXT, head TEXT, runner TEXT,
  flow TEXT, capabilities TEXT, generation INTEGER, token_hash TEXT, heartbeat INTEGER, expires INTEGER,
  started INTEGER, deadline INTEGER, ended INTEGER, status TEXT, cleanup TEXT, budget_cents INTEGER,
  UNIQUE(task,generation)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_worker ON attempts((1)) WHERE status IN ('leased','building','verifying','quarantine');
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT REFERENCES tasks, op TEXT UNIQUE, action TEXT, actor TEXT,
  expected INTEGER, state TEXT, ref TEXT, at INTEGER
);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'append only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'append only'); END;
CREATE TABLE IF NOT EXISTS outbox (
  op TEXT PRIMARY KEY REFERENCES events(op), effect TEXT, status TEXT, retries INTEGER DEFAULT 0,
  external_ref TEXT, at INTEGER
);
CREATE TABLE IF NOT EXISTS evidence (
  digest TEXT PRIMARY KEY, task TEXT, attempt TEXT REFERENCES attempts, run TEXT, stage TEXT, candidate TEXT,
  verifier TEXT, uri TEXT, created INTEGER, expires INTEGER, visibility TEXT, redaction TEXT,
  decision TEXT, checks TEXT
);
CREATE TABLE IF NOT EXISTS decisions (
  task TEXT REFERENCES tasks, actor TEXT, action TEXT, decision TEXT, head TEXT, scope TEXT, policy TEXT,
  proof TEXT, at INTEGER, revoked INTEGER, reason TEXT
);
CREATE TABLE IF NOT EXISTS deployments (
  task TEXT PRIMARY KEY REFERENCES tasks, project TEXT, merge_sha TEXT, observed TEXT, release TEXT, rollback TEXT,
  outcomes TEXT, deadline INTEGER, owner TEXT
);
CREATE TABLE IF NOT EXISTS controls (
  id INTEGER PRIMARY KEY CHECK(id=1), admission INTEGER, publication INTEGER, heartbeat INTEGER
);
INSERT OR IGNORE INTO controls VALUES(1,1,1,0);
CREATE INDEX IF NOT EXISTS pending_outbox_op ON outbox(op) WHERE status!='done';
CREATE TABLE IF NOT EXISTS cleanup_obligations (
  op TEXT PRIMARY KEY REFERENCES events(op), task TEXT NOT NULL REFERENCES tasks,
  attempt TEXT NOT NULL REFERENCES attempts, run TEXT NOT NULL, stage TEXT NOT NULL,
  pool TEXT NOT NULL, opened INTEGER NOT NULL, resolved INTEGER, receipt TEXT UNIQUE,
  UNIQUE(attempt,run,stage,pool)
);
CREATE INDEX IF NOT EXISTS pending_cleanup ON cleanup_obligations(pool,task) WHERE resolved IS NULL;
-- Recover interrupted v1/v2 tasks, even if a later cancel overwrote the resume hint.
INSERT OR IGNORE INTO cleanup_obligations(op,task,attempt,run,stage,pool,opened)
 SELECT e.op,t.id,a.id,a.run,CASE WHEN a.status='quarantine' THEN 'offline' ELSE 'pr-head' END,
        'shared',e.at
 FROM tasks t JOIN attempts a ON a.id=t.attempt JOIN events e ON e.task=t.id
 JOIN outbox o ON o.op=e.op
 WHERE o.effect='cancel-cleanup' AND t.state IN ('blocked','cancelled','rejected')
 AND NOT EXISTS(SELECT 1 FROM events later WHERE later.task=t.id AND later.seq>e.seq
                AND later.action IN ('cleanup','claim'));
CREATE TABLE IF NOT EXISTS release_history (
  task TEXT NOT NULL REFERENCES tasks, version INTEGER NOT NULL, actor TEXT NOT NULL, at INTEGER,
  deployed TEXT, release TEXT, rollback TEXT, outcomes TEXT, deadline INTEGER NOT NULL,
  merge_receipt TEXT, reason TEXT, PRIMARY KEY(task,version)
);
CREATE TRIGGER IF NOT EXISTS history_no_update BEFORE UPDATE ON release_history
 BEGIN SELECT RAISE(ABORT,'append only'); END;
CREATE TRIGGER IF NOT EXISTS history_no_delete BEFORE DELETE ON release_history
 BEGIN SELECT RAISE(ABORT,'append only'); END;
INSERT OR IGNORE INTO release_history(task,version,actor,deployed,release,rollback,outcomes,deadline,reason)
 SELECT task,-1,'migration',observed,release,rollback,outcomes,deadline,'legacy-unverified'
 FROM deployments WHERE observed IS NOT NULL;
PRAGMA user_version=3;
