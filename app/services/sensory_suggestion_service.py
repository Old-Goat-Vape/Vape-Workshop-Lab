"""Moderated, additive vocabulary changes. No tasting data is included in requests."""
import unicodedata

from db import get_db
from services import sensory_vocabulary as vocab
from models import tvw_admin_repo

SCHEMA = """
CREATE TABLE IF NOT EXISTS sensory_descriptor_suggestions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    requester_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    parent_id TEXT NOT NULL,
    label TEXT NOT NULL,
    label_key TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','added','matched','declined')),
    resolved_id TEXT,
    reviewed_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    reviewed_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_sensory_pending_member
    ON sensory_descriptor_suggestions(requester_id,parent_id,label_key) WHERE status='pending';
CREATE INDEX IF NOT EXISTS idx_sensory_suggestion_status ON sensory_descriptor_suggestions(status,id);
CREATE TABLE IF NOT EXISTS sensory_approved_descriptors (
    id TEXT PRIMARY KEY,
    parent_id TEXT NOT NULL,
    label TEXT NOT NULL,
    label_key TEXT NOT NULL,
    suggestion_id INTEGER UNIQUE REFERENCES sensory_descriptor_suggestions(id),
    UNIQUE(parent_id,label_key)
);
"""

def normalized(value):
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()

def current_nodes(db=None):
    db = db if db is not None else get_db()
    return tuple(vocab.NODES) + tuple(
        (row["id"], row["label"], row["parent_id"], None)
        for row in db.execute("SELECT id,label,parent_id FROM sensory_approved_descriptors ORDER BY rowid")
    )

def choices():
    nodes = current_nodes()
    lookup = {key: (label,parent) for key,label,parent,_ in nodes}
    def path(key):
        label,parent = lookup[key]
        return path(parent) + " / " + label if parent else label
    return sorted(((key,path(key)) for key in lookup), key=lambda item:item[1].casefold())

def validated(nodes, parent_id, label):
    label = " ".join(label.split())
    if not 1 <= len(label) <= 80 or any(unicodedata.category(c).startswith("C") for c in label):
        raise ValueError("Enter a descriptor of 1–80 characters.")
    if parent_id not in {key for key,_,_,_ in nodes}:
        raise ValueError("Choose an existing family or branch.")
    return label

def existing(nodes, parent_id, label):
    key = normalized(label)
    return next((i for i,l,p,_ in nodes if p == parent_id and normalized(l) == key), None)

def submit(user_id, parent_id, label, reason):
    db = get_db()
    with db:
        db.execute("BEGIN IMMEDIATE")
        nodes = current_nodes(db)
        label = validated(nodes,parent_id,label)
        reason = reason.strip()
        if len(reason) > 1000:
            raise ValueError("Keep the explanation to 1000 characters.")
        if existing(nodes,parent_id,label):
            raise ValueError("That descriptor already exists in this branch.")
        if db.execute("SELECT COUNT(*) FROM sensory_descriptor_suggestions WHERE requester_id=? AND status='pending'",(user_id,)).fetchone()[0] >= 20:
            raise ValueError("You have 20 pending suggestions. Please wait for review.")
        result = db.execute("""
            INSERT INTO sensory_descriptor_suggestions(requester_id,parent_id,label,label_key,reason)
            VALUES(?,?,?,?,?) ON CONFLICT(requester_id,parent_id,label_key) WHERE status='pending' DO NOTHING
        """,(user_id,parent_id,label,normalized(label),reason))
        return result.rowcount == 1

def pending_count():
    return get_db().execute("SELECT COUNT(*) FROM sensory_descriptor_suggestions WHERE status='pending'").fetchone()[0]

def member_requests(user_id):
    return get_db().execute("""
        SELECT s.*, d.label AS approved_label FROM sensory_descriptor_suggestions s
        LEFT JOIN sensory_approved_descriptors d ON d.id=s.resolved_id
        WHERE requester_id=? ORDER BY s.id DESC LIMIT 50
    """,(user_id,)).fetchall()

def pending_requests(page=1):
    return get_db().execute("""
        SELECT s.*,u.username FROM sensory_descriptor_suggestions s
        LEFT JOIN users u ON u.id=s.requester_id WHERE s.status='pending'
        ORDER BY s.id LIMIT 30 OFFSET ?
    """,((page-1)*30,)).fetchall()

def review(request_id, actor_id, actor_role, action, parent_id, label, target_id):
    db = get_db()
    with db:
        db.execute("BEGIN IMMEDIATE")
        item = db.execute("SELECT * FROM sensory_descriptor_suggestions WHERE id=?",(request_id,)).fetchone()
        if not item or item["status"] != "pending":
            raise ValueError("This suggestion is no longer awaiting review.")
        nodes = current_nodes(db)
        resolved_id = None
        if action == "add":
            label = validated(nodes,parent_id,label)
            if existing(nodes,parent_id,label):
                raise ValueError("This descriptor already exists. Match it instead.")
            resolved_id = "community." + str(request_id)
            db.execute("""
                INSERT INTO sensory_approved_descriptors(id,parent_id,label,label_key,suggestion_id)
                VALUES(?,?,?,?,?)
            """,(resolved_id,parent_id,label,normalized(label),request_id))
            status = "added"
        elif action == "match":
            if target_id not in {key for key,_,_,_ in nodes}:
                raise ValueError("Choose an existing descriptor to match.")
            status,resolved_id = "matched",target_id
        elif action == "decline":
            status = "declined"
        else:
            raise ValueError("Choose a valid review action.")
        db.execute("""
            UPDATE sensory_descriptor_suggestions SET status=?,resolved_id=?,reviewed_by=?,reviewed_at=CURRENT_TIMESTAMP
            WHERE id=?
        """,(status,resolved_id,actor_id,request_id))
        tvw_admin_repo.insert_admin_audit_log(actor_user_id=actor_id,actor_role=actor_role,
            action="sensory_descriptor_"+status,target_type="sensory_descriptor_suggestion",target_id=request_id,
            details={"descriptor_id":resolved_id,"parent_id":parent_id if status=="added" else None},commit=False)
