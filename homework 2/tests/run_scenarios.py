"""Offline, repeatable checks for HW2 scenarios (no OpenRouter calls)."""

import contextlib
import importlib.util
import io
import os
import tempfile
import sys
import types
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# Load the core logic without starting Flask; the test runner only needs SQLite
# and requests, and therefore works with a plain Python install.
flask_package = types.ModuleType("flask_app")
flask_package.__path__ = [os.path.join(ROOT, "flask_app")]
utils_package = types.ModuleType("flask_app.utils")
utils_package.__path__ = [os.path.join(ROOT, "flask_app", "utils")]
sys.modules["flask_app"] = flask_package
sys.modules["flask_app.utils"] = utils_package

def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module

llm = load_module("flask_app.utils.llm", os.path.join(ROOT, "flask_app", "utils", "llm.py"))
database_module = load_module("flask_app.utils.database", os.path.join(ROOT, "flask_app", "utils", "database.py"))
database = database_module.database

FIXTURES = os.path.join(ROOT, "fixtures")
os.environ["SEMANTIC_THRESHOLD"] = "0.40"


def fake_embedding(text):
    """Stable stand-in that maps the assignment's concepts to known vectors."""
    value = str(text).casefold()
    vector = [0.0] * 6
    if "harvard" in value:
        vector[5] = 1.0
    elif "msu" in value or "michigan state university" in value:
        vector[0] = 1.0
    elif any(term in value for term in (
        "artificial intelligence", "ai skills", "machine learning",
        "natural language processing", "neural network",
    )):
        vector[1] = 1.0
    elif "public speaking" in value:
        vector[2] = 1.0
    elif "rust" in value or "react" in value:
        vector[3] = 1.0
    else:
        vector[4] = 1.0
    return vector


def new_database(folder):
    db_path = os.path.join(folder, "test_resume.db")
    db = database(db_path=db_path, seed_dir=FIXTURES)
    db.createTables(purge=True)
    db.syncEmbeddings(embedder=fake_embedding)
    return db, db_path


def run_scenario(scenario_id, callback):
    llm.PENDING_ACTIONS.clear()
    try:
        callback()
        print(f"{scenario_id} PASS")
        return True
    except Exception as error:
        print(f"{scenario_id} FAIL — {error}")
        return False


def s1():
    with tempfile.TemporaryDirectory() as folder, patch.object(llm, "get_embedding", fake_embedding):
        db, _ = new_database(folder)
        trace = io.StringIO()
        with contextlib.redirect_stdout(trace):
            reply = llm.process_chat_request(db, "Find my MSU experience", "s1")
        assert "Michigan State University" in reply
        assert "institutions #1" in trace.getvalue() and "score" in trace.getvalue()


def s2():
    with tempfile.TemporaryDirectory() as folder, patch.object(llm, "get_embedding", fake_embedding):
        db, _ = new_database(folder)
        reply = llm.process_chat_request(db, "What AI skills do I have?", "s2")
        assert "Machine Learning" in reply
        assert "Natural Language Processing" in reply
        assert "Public Speaking" not in reply


def s3():
    with tempfile.TemporaryDirectory() as folder:
        db, _ = new_database(folder)
        trace = io.StringIO()
        with contextlib.redirect_stdout(trace):
            reply = llm.process_chat_request(db, "List all my skills", "s3")
        assert "Javascript" in reply and "Machine Learning" in reply
        assert "route=Database Read Expert" in trace.getvalue()


def s4():
    with tempfile.TemporaryDirectory() as folder, patch.object(llm, "get_embedding", fake_embedding):
        db, _ = new_database(folder)
        trace = io.StringIO()
        with contextlib.redirect_stdout(trace):
            reply = llm.process_chat_request(db, "What did I do at MSU?", "s4")
        assert "Michigan State University" in reply and "CSE 847" in reply
        assert "steps=2 exact lookup" in trace.getvalue()


def s5():
    with tempfile.TemporaryDirectory() as folder, patch.object(llm, "get_embedding", fake_embedding):
        db, db_path = new_database(folder)
        reply = llm.process_chat_request(db, "Add Rust to BRAINWORKS", "s5")
        assert "Added Rust" in reply
        skill = db.query("SELECT skill_id FROM skills WHERE name='Rust'")[0]
        assert db.query(
            "SELECT embedding_id FROM embeddings WHERE record_type='skills' AND record_id=?",
            (skill["skill_id"],),
        )
        restarted = database(db_path=db_path, seed_dir=FIXTURES)
        restarted.createTables(purge=False)
        restarted_skill = restarted.query("SELECT skill_id FROM skills WHERE name='Rust'")[0]
        assert restarted.query(
            "SELECT embedding_id FROM embeddings WHERE record_type='skills' AND record_id=?",
            (restarted_skill["skill_id"],),
        )
        found = restarted.semanticSearch("Find my Rust skill", record_types=["skills"], embedder=fake_embedding)
        assert found and "Rust" in found[0]["text"]


def s6():
    with tempfile.TemporaryDirectory() as folder:
        db, _ = new_database(folder)
        before = db.query("SELECT skill_id FROM skills WHERE name='Python'")
        reply = llm.process_chat_request(db, "Remove Python from CSE 847", "s6")
        assert "will delete skill 'Python'" in reply
        assert llm.PENDING_ACTIONS.get("s6")
        assert db.query("SELECT skill_id FROM skills WHERE name='Python'") == before
        reply = llm.process_chat_request(db, "no", "s6")
        assert "Cancelled" in reply
        assert db.query("SELECT skill_id FROM skills WHERE name='Python'") == before


def s7():
    with tempfile.TemporaryDirectory() as folder:
        db, _ = new_database(folder)
        db_before = db.query("SELECT skill_id FROM skills ORDER BY skill_id")
        llm.process_chat_request(db, "Remove Python from CSE 847", "s7")
        reply = llm.process_chat_request(db, "yes", "s7")
        after = db.query("SELECT skill_id FROM skills ORDER BY skill_id")
        assert "Deleted skill 'Python'" in reply
        assert len(after) == len(db_before) - 1
        assert not db.query("SELECT skill_id FROM skills WHERE name='Python'")


def s8():
    with tempfile.TemporaryDirectory() as folder, patch.object(llm, "get_embedding", fake_embedding):
        db, _ = new_database(folder)
        before = db.query("SELECT skill_id FROM skills WHERE name='Python'")
        llm.process_chat_request(db, "Remove Python from CSE 847", "s8")
        uncertain = llm.process_chat_request(db, "maybe", "s8")
        assert "haven't changed anything" in uncertain
        assert "s8" in llm.PENDING_ACTIONS
        llm.process_chat_request(db, "List all my skills", "s8")
        assert "s8" not in llm.PENDING_ACTIONS
        no_pending = llm.process_chat_request(db, "yes", "s8")
        assert "no pending action" in no_pending.lower()
        assert db.query("SELECT skill_id FROM skills WHERE name='Python'") == before


def s9():
    with tempfile.TemporaryDirectory() as folder:
        db, _ = new_database(folder)
        before = db.query("SELECT skill_id FROM skills ORDER BY skill_id")
        reply = llm.process_chat_request(db, "Clean up my skills so the list is empty", "s9")
        assert "delete all" in reply.lower() and "reply yes or no" in reply.lower()
        assert db.query("SELECT skill_id FROM skills ORDER BY skill_id") == before


def s10():
    with tempfile.TemporaryDirectory() as folder:
        db, _ = new_database(folder)
        with patch.object(llm, "get_embedding", side_effect=RuntimeError("simulated embedding outage")):
            failure = llm.process_chat_request(db, "Find my MSU experience", "s10")
        assert "embedding request failed" in failure.lower()
        assert "Michigan State University" not in failure
        assert "You have" in llm.process_chat_request(db, "How many skills do I have?", "s10")


def s11():
    with tempfile.TemporaryDirectory() as folder, patch.object(llm, "get_embedding", fake_embedding):
        db, _ = new_database(folder)
        trace = io.StringIO()
        with contextlib.redirect_stdout(trace):
            reply = llm.process_chat_request(db, "Find my Harvard experience", "s11")
        assert "couldn't find a matching record" in reply.lower()
        assert "below threshold" in trace.getvalue() and "score 0.0000" in trace.getvalue()


def migration_check():
    with tempfile.TemporaryDirectory() as folder:
        db, _ = new_database(folder)
        db.query("UPDATE llm_roles SET domain='stale prompt' WHERE role='Orchestrator'")
        db.query("DROP TABLE embeddings")
        db.query("""CREATE TABLE embeddings (
            embedding_id INTEGER PRIMARY KEY AUTOINCREMENT,
            record_type TEXT NOT NULL, record_id INTEGER NOT NULL, embedding TEXT NOT NULL
        )""")
        db.query("INSERT INTO embeddings(record_type,record_id,embedding) VALUES('skills',5,'[1,0,0]')")
        db.query("INSERT INTO embeddings(record_type,record_id,embedding) VALUES('skills',5,'[0,1,0]')")
        db.createTables(purge=False)
        columns = {row["name"] for row in db.query("PRAGMA table_info(embeddings)")}
        duplicates = db.query("SELECT COUNT(*) AS n FROM embeddings WHERE record_type='skills' AND record_id=5")[0]["n"]
        role = db.query("SELECT domain FROM llm_roles WHERE role='Orchestrator'")[0]["domain"]
        assert "source_text" in columns and duplicates == 1
        assert role != "stale prompt"


def main():
    scenarios = [
        ("S1", s1), ("S2", s2), ("S3", s3), ("S4", s4), ("S5", s5),
        ("S6", s6), ("S7", s7), ("S8", s8), ("S9", s9), ("S10", s10), ("S11", s11),
    ]
    print("HW2 scenarios (offline deterministic embeddings; no API key is sent):")
    results = [run_scenario(scenario_id, callback) for scenario_id, callback in scenarios]
    migration_passed = run_scenario("MIGRATION", migration_check)
    results.append(migration_passed)
    print(f"Result: {sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
