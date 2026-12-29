"""Verify one-use device approvals with OpenSSL. This module cannot run a workload."""

import base64
import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import tempfile
import time

ID = re.compile("[0-9a-f]{64}")
ACTIONS = ("mitigation", "response", "servers", "action", "threats", "device")


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def public_key(root, device, *, history=False):
    if not ID.fullmatch(device):
        raise ValueError()
    path = root / "devices" / device
    if not history and (root / "devices" / (device + ".revoked")).exists():
        raise ValueError()
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
        or info.st_size > 1024
        or digest(path.read_bytes()) != device
    ):
        raise ValueError()
    return path


def verify(root, envelope, *, history=False):
    if set(envelope) != {"message", "signature"}:
        raise ValueError()
    msg = envelope["message"]
    if (
        set(msg) != {"v", "device", "realm", "nonce", "at", "action", "intent"}
        or msg["v"] != "eden-approval/1"
        or msg["action"] not in ACTIONS
        or type(msg["at"]) is not int
        or not all(ID.fullmatch(msg[k]) for k in ("nonce", "realm", "intent", "device"))
        or msg["realm"] != (root / "realm").read_text().strip()
    ):
        raise ValueError()
    signature = base64.b64decode(envelope["signature"], validate=True)
    if not 64 <= len(signature) <= 80:
        raise ValueError()
    key = public_key(root, msg["device"], history=history)
    with tempfile.NamedTemporaryFile(dir=root) as temp:
        temp.write(signature)
        temp.flush()
        subprocess.run(
            ["/usr/bin/openssl", "dgst", "-sha256", "-verify", str(key), "-signature", temp.name],
            input=canonical(msg),
            timeout=4,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def record(root, raw):
    if len(raw) > 4096:
        raise ValueError()
    envelope = json.loads(raw)
    msg = envelope["message"]
    if type(msg["at"]) is not int or not -5 <= time.time() - msg["at"] <= 45:
        raise ValueError()
    verify(root, envelope)
    body = canonical(envelope).decode()
    db = sqlite3.connect(root / "approvals.sqlite", timeout=3)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS approvals(nonce TEXT UNIQUE, body TEXT, chain TEXT)")
            public_key(root, msg["device"])
            if not -5 <= time.time() - msg["at"] <= 45:
                raise ValueError()
            last = db.execute("SELECT chain FROM approvals ORDER BY rowid DESC LIMIT 1").fetchone()
            prior = last[0] if last else "0" * 64
            chain = digest((prior + body).encode())
            db.execute("INSERT INTO approvals VALUES (?,?,?)", (msg["nonce"], body, chain))
            return {"prior": prior, "chain": chain, "accepted": True}
    finally:
        db.close()


def audit(root, checkpoint=None):
    """Check all signatures and sequence links, including retired public keys."""
    db = sqlite3.connect((root / "approvals.sqlite").as_uri() + "?mode=ro", uri=True)
    prior = "0" * 64
    found = checkpoint is None
    count = 0
    try:
        for nonce, body, chain in db.execute("SELECT nonce,body,chain FROM approvals ORDER BY rowid"):
            entry = json.loads(body)
            if (
                entry["message"]["nonce"] != nonce
                or canonical(entry).decode() != body
                or digest((prior + body).encode()) != chain
            ):
                raise ValueError()
            verify(root, entry, history=True)
            prior = chain
            count += 1
            found |= checkpoint == chain
        if not found:
            raise ValueError()
        return dict(head=prior, count=count)
    finally:
        db.close()
