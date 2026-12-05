"""
database.py — manages all interactions with the SQLite database.

A database is an organized way to store and retrieve data. We use SQLite,
which stores everything in a single file (resume.db) — no server needed.

This file is organized as a class called `database`. You learned about classes
in your OOP course: a class bundles related data and functions together.
Here, the class bundles all database operations (creating tables, inserting
data, querying data) into one place.

HOW THE DATA IS ORGANIZED:
  institutions  (e.g. Michigan State University)
      └── positions  (e.g. Instructor)
              └── experiences  (e.g. CSE 491)
                      └── skills  (e.g. Python, level 10)
"""

import sqlite3
import csv
import json
import math
import os
from io import StringIO

# Path to the SQLite database file — created automatically on first run
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DB_PATH = os.path.join(PROJECT_ROOT, 'flask_app', 'database', 'resume.db')
DEFAULT_SEED_DIR = os.path.join(PROJECT_ROOT, 'flask_app', 'database', 'initial_data')
DEFAULT_SCHEMA_DIR = os.path.join(PROJECT_ROOT, 'flask_app', 'database', 'create_tables')

# Tables must be created in this order because of foreign key relationships.
# For example, 'positions' references 'institutions', so institutions must exist first.
TABLE_ORDER = ['institutions', 'positions', 'experiences', 'skills', 'llm_roles', 'embeddings']


class database:
    """
    Manages all interactions with the SQLite resume database.

    Usage:
        db = database()
        db.createTables(purge=True)   # sets up tables and loads CSV data
        data = db.getResumeData()     # returns the full resume as a dict
    """

    def __init__(self, db_path=None, seed_dir=None):
        """
        Store the path to the database file.
        Unlike PostgreSQL, SQLite needs no username, password, or host —
        just a file path.
        """
        self.db_path = os.path.abspath(db_path or DB_PATH)
        self.seed_dir = os.path.abspath(seed_dir or DEFAULT_SEED_DIR)
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)

    # ------------------------------------------------------------------
    # CORE QUERY FUNCTION
    # ------------------------------------------------------------------

    def query(self, sql, params=()):
        """
        Execute any SQL statement and return results as a list of dicts.

        Args:
            sql    (str):   The SQL statement to run.
            params (tuple): Values to safely substitute into the SQL.

        Returns:
            list: A list of dicts for SELECT queries; empty list otherwise.

        WHY params INSTEAD OF F-STRINGS?
            Never put user input directly into SQL like:
                f"SELECT * FROM users WHERE name = '{name}'"
            A malicious user could type  '; DROP TABLE users; --  as their name.
            Using params=() tells SQLite to treat the value as data, not code.
            This is called "parameterized queries" and prevents SQL injection.
        """
        # Connect to the database file (creates it if it doesn't exist)
        connection = sqlite3.connect(self.db_path)
        connection.execute("PRAGMA foreign_keys = ON")

        # row_factory lets us access columns by name: row['title']
        # instead of by index: row[0]
        connection.row_factory = sqlite3.Row

        cursor = connection.cursor()
        cursor.execute(sql, params)

        # Only fetch rows for queries that return data
        results = []
        if sql.strip().upper().startswith(('SELECT', 'PRAGMA')):
            results = [dict(row) for row in cursor.fetchall()]

        connection.commit()
        connection.close()
        return results

    # ------------------------------------------------------------------
    # TABLE SETUP
    # ------------------------------------------------------------------

    def createTables(self, purge=False, seed_dir=None):
        """
        Create all database tables and load initial data from CSV files.

        Args:
            purge (bool): If True, drop existing tables first (fresh start).

        # QUESTION: What would happen if you ran the app twice without purge=True?
        #           The INSERT statements would try to insert duplicate IDs.
        #           Try it — comment out purge=True in __init__.py and restart.
        """
        seed_dir = os.path.abspath(seed_dir or self.seed_dir)

                                                    # Check whether the database already exists
        is_new_database = not os.path.exists(self.db_path) or os.path.getsize(self.db_path) == 0

        if purge:
            for table in reversed(TABLE_ORDER):
                self.query(f"DROP TABLE IF EXISTS {table}")

        for table in TABLE_ORDER:
            self._create_table(DEFAULT_SCHEMA_DIR, table)

        if is_new_database or purge:
            for table in TABLE_ORDER:
                if table != 'llm_roles':
                    self._seed_table(seed_dir, table)

        # Prompt edits should take effect on every launch, while user data remains persistent.
        self._seed_table(seed_dir, 'llm_roles', replace=True)
        self._migrate_embeddings_table()

    def _migrate_embeddings_table(self):
        columns = {row['name'] for row in self.query("PRAGMA table_info(embeddings)")}
        if 'source_text' not in columns:
            self.query("ALTER TABLE embeddings ADD COLUMN source_text TEXT")
        self.query(
            "DELETE FROM embeddings WHERE embedding_id NOT IN "
            "(SELECT MAX(embedding_id) FROM embeddings GROUP BY record_type, record_id)"
        )
        self.query(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_embeddings_record "
            "ON embeddings(record_type, record_id)"
        )

    def _create_table(self, data_folder, table):
        """Read the .sql file for a table and execute it."""
        sql_file = os.path.join(data_folder, f'{table}.sql')
        with open(sql_file) as f:
            self.query(f.read())

    def _seed_table(self, seed_dir, table, replace=False):
        """
        Load initial data from a CSV file into a table.

        The CSV files in flask_app/database/initial_data/ are where you
        customize the resume content. Each file corresponds to one table.

        # NOTE: Edit these CSV files to add your own resume data!
        #       Restart the app after editing to reload the database.
        """
        csv_file = os.path.join(seed_dir, f'{table}.csv')
        if table == 'llm_roles' and not os.path.exists(csv_file):
            csv_file = os.path.join(DEFAULT_SEED_DIR, f'{table}.csv')

        if not os.path.exists(csv_file):
            return

        with open(csv_file, encoding='utf-8-sig', newline='') as f:
            reader = csv.DictReader(f)
            rows = list(reader)

        if not rows:
            return

        columns = list(rows[0].keys())
        placeholders = ', '.join(['?' for _ in columns])
        column_names = ', '.join(columns)
        if replace:
            self.query(f"DELETE FROM {table}")
        sql = f"INSERT OR IGNORE INTO {table} ({column_names}) VALUES ({placeholders})"

        # Convert "NULL" strings from CSV into Python None values
        values = [
            tuple(None if cell == 'NULL' else cell for cell in row.values())
            for row in rows
        ]

        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        cursor = connection.cursor()
        cursor.executemany(sql, values)
        connection.commit()
        connection.close()
        print(f"  Loaded data for table: {table}")

       
    # ------------------------------------------------------------------
    # RESUME DATA
    # ------------------------------------------------------------------

    def getResumeData(self):
        """
        Return the full resume as a nested dictionary.

        Structure:
            {
              inst_id: {
                'name': '...', 'type': '...',
                'positions': {
                  position_id: {
                    'title': '...', 'start_date': '...',
                    'experiences': {
                      experience_id: {
                        'name': '...', 'description': '...',
                        'skills': { skill_id: {'name': '...', 'skill_level': 7} }
                      }
                    }
                  }
                }
              }
            }

        This nested structure is passed directly to the resume.html template,
        where Jinja2 loops over it to render the page.
        """
        resume = {}

        for institution in self.query("SELECT * FROM institutions"):
            inst_id = institution['inst_id']
            resume[inst_id] = dict(institution)
            resume[inst_id]['positions'] = {}

            positions = self.query(
                "SELECT * FROM positions WHERE inst_id = ? ORDER BY start_date DESC",
                (inst_id,)
            )

            for position in positions:
                pos_id = position['position_id']
                resume[inst_id]['positions'][pos_id] = dict(position)
                resume[inst_id]['positions'][pos_id]['experiences'] = {}

                experiences = self.query(
                    "SELECT * FROM experiences WHERE position_id = ? ORDER BY start_date DESC",
                    (pos_id,)
                )

                for experience in experiences:
                    exp_id = experience['experience_id']
                    resume[inst_id]['positions'][pos_id]['experiences'][exp_id] = dict(experience)
                    resume[inst_id]['positions'][pos_id]['experiences'][exp_id]['skills'] = {}

                    skills = self.query(
                        "SELECT * FROM skills WHERE experience_id = ?",
                        (exp_id,)
                    )

                    for skill in skills:
                        skill_id = skill['skill_id']
                        resume[inst_id]['positions'][pos_id]['experiences'][exp_id]['skills'][skill_id] = dict(skill)

        self._format_dates(resume)
        return resume

    def _format_dates(self, resume):
        """
        Convert raw date strings like '2019-01-01' to 'YYYY-MM' format.
        None end_dates become 'Present'.
        Modifies the resume dict in place.
        """
        for institution in resume.values():
            for position in institution['positions'].values():
                position['start_date'] = self._short_date(position['start_date'])
                position['end_date'] = self._short_date(position['end_date']) or 'Present'

                for experience in position['experiences'].values():
                    experience['start_date'] = self._short_date(experience['start_date'])
                    experience['end_date'] = self._short_date(experience['end_date']) or ''

    def _short_date(self, date_string):
        """Return just the 'YYYY-MM' part of a date string, or None."""
        if date_string:
            return str(date_string)[:7]
        return None

    def getResumeText(self):
        """
        Return the resume as a plain-text string, used as context for the AI.

        # NOTE: This is exactly what the AI reads about you before answering
        #       questions. Edit your CSV files to change what it knows.
        # QUESTION: What information would you add to make the AI more helpful?
        """
        resume = self.getResumeData()
        lines = []

        for institution in resume.values():
            lines.append(f"\nInstitution: {institution['name']} ({institution['type']}) — {institution.get('city', '')}, {institution.get('state', '')}")

            for position in institution['positions'].values():
                lines.append(f"  Position: {position['title']} ({position['start_date']} to {position['end_date']})")
                lines.append(f"  Responsibilities: {position.get('responsibilities', '')}")

                for experience in position['experiences'].values():
                    lines.append(f"    Experience: {experience['name']} — {experience.get('description', '')}")

                    for skill in experience['skills'].values():
                        lines.append(f"      Skill: {skill['name']} (level {skill['skill_level']}/10)")

        return '\n'.join(lines)

    def getLLMRoles(self):
        """
        Return every row of llm_roles as a dict keyed by role name, e.g.
            {"Database Read Expert": {"role": ..., "domain": ..., ...}, ...}
        This is what each expert's config gets looked up from in llm.py.
        """
        rows = self.query("SELECT * FROM llm_roles")
        return {row['role']: row for row in rows}
    def insertRows(self, table, columns, values):
        """
        Insert one row into table. Any value that starts with "(SELECT" is
        inlined directly into the SQL instead of bound as a parameter, so the
        Database Write Expert's generated code can resolve a foreign key by
        name instead of needing to know the numeric ID, e.g.
            "(SELECT experience_id FROM experiences WHERE name = 'MSU Research')"
        """
        value_sql, bound_params = [], []
        for value in values:
            if isinstance(value, str) and value.strip().startswith("(SELECT"):
                value_sql.append(value)
            else:
                value_sql.append("?")
                bound_params.append(value)
        sql = f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join(value_sql)})"
        self.query(sql, tuple(bound_params)) 

    @staticmethod
    def _valid_embedding(embedding):
        return (
            isinstance(embedding, list)
            and bool(embedding)
            and all(isinstance(value, (int, float)) and math.isfinite(value) for value in embedding)
            and any(value != 0 for value in embedding)
        )

    def getSemanticRecords(self):
        """Return each searchable resume record with the exact text to embed."""
        records = []
        queries = {
            'institutions': """SELECT inst_id AS record_id,
                trim(coalesce(name,'') || ' ' || coalesce(type,'') || ' ' ||
                     coalesce(department,'') || ' ' || coalesce(city,'') || ' ' || coalesce(state,'')) AS text
                FROM institutions""",
            'positions': """SELECT p.position_id AS record_id,
                trim(coalesce(p.title,'') || ' ' || coalesce(p.responsibilities,'') || ' ' || coalesce(i.name,'')) AS text
                FROM positions p LEFT JOIN institutions i ON i.inst_id=p.inst_id""",
            'experiences': """SELECT e.experience_id AS record_id,
                trim(coalesce(e.name,'') || ' ' || coalesce(e.description,'') || ' ' ||
                     coalesce(p.title,'') || ' ' || coalesce(i.name,'')) AS text
                FROM experiences e LEFT JOIN positions p ON p.position_id=e.position_id
                LEFT JOIN institutions i ON i.inst_id=p.inst_id""",
            'skills': """SELECT s.skill_id AS record_id,
                trim(coalesce(s.name,'') || ' skill level ' || coalesce(s.skill_level,'') || ' ' ||
                     coalesce(e.name,'')) AS text
                FROM skills s LEFT JOIN experiences e ON e.experience_id=s.experience_id""",
        }
        for record_type, sql in queries.items():
            for row in self.query(sql):
                records.append({
                    'record_type': record_type,
                    'record_id': row['record_id'],
                    'text': row['text'],
                })
        return records

    def saveEmbedding(self, record_type, record_id, embedding, source_text=''):
        if not self._valid_embedding(embedding):
            raise ValueError('Invalid embedding: expected a finite, non-zero vector')
        connection = sqlite3.connect(self.db_path)
        try:
            connection.execute(
                """INSERT INTO embeddings(record_type, record_id, source_text, embedding)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(record_type, record_id) DO UPDATE SET
                   source_text=excluded.source_text, embedding=excluded.embedding""",
                (record_type, record_id, source_text, json.dumps(embedding))
            )
            connection.commit()
        finally:
            connection.close()

    def deleteEmbedding(self, record_type, record_id):
        self.query(
            'DELETE FROM embeddings WHERE record_type = ? AND record_id = ?',
            (record_type, record_id)
        )

    def syncEmbeddings(self, embedder=None):
        """Create missing vectors and refresh vectors whose source text changed."""
        batch_mode = embedder is None
        if embedder is None:
            from flask_app.utils.llm import get_embeddings
            embedder = get_embeddings
        current = self.getSemanticRecords()
        current_keys = {(row['record_type'], row['record_id']) for row in current}
        stored = self.query('SELECT record_type, record_id, source_text, embedding FROM embeddings')
        stored_text = {(row['record_type'], row['record_id']): row['source_text'] for row in stored}
        stored_vectors = {}
        for row in stored:
            try:
                stored_vectors[(row['record_type'], row['record_id'])] = json.loads(row['embedding'])
            except (TypeError, json.JSONDecodeError):
                stored_vectors[(row['record_type'], row['record_id'])] = None
        for row in stored:
            key = (row['record_type'], row['record_id'])
            if key not in current_keys:
                self.deleteEmbedding(*key)

        saved = 0
        failures = 0
        pending = []
        for row in current:
            key = (row['record_type'], row['record_id'])
            if stored_text.get(key) == row['text'] and self._valid_embedding(stored_vectors.get(key)):
                continue
            if key in stored_text:
                self.deleteEmbedding(*key)
            pending.append(row)

        if batch_mode and pending:
            try:
                vectors = embedder([row['text'] for row in pending])
                if not isinstance(vectors, list) or len(vectors) != len(pending):
                    raise ValueError('Embedding service returned the wrong number of vectors')
                for row, vector in zip(pending, vectors):
                    self.saveEmbedding(row['record_type'], row['record_id'], vector, row['text'])
                    saved += 1
            except Exception as error:
                failures = len(pending)
                print(f"[EMBEDDING] Could not index {failures} records: {error}")
        else:
            for row in pending:
                try:
                    vector = embedder(row['text'])
                    self.saveEmbedding(row['record_type'], row['record_id'], vector, row['text'])
                    saved += 1
                except Exception as error:
                    failures += 1
                    print(f"[EMBEDDING] Could not index {row['record_type']} #{row['record_id']}: {error}")
        return {'saved': saved, 'failures': failures}

    def semanticSearch(self, question, top_k=5, record_types=None, embedder=None, include_below_threshold=False):
        if embedder is None:
            from flask_app.utils.llm import get_embedding
            embedder = get_embedding
        query_embedding = embedder(question)
        if not self._valid_embedding(query_embedding):
            raise ValueError('The query embedding is empty, zero, or invalid')

        allowed = set(record_types) if record_types else None
        records = {
            (row['record_type'], row['record_id']): row['text']
            for row in self.getSemanticRecords()
        }
        stored = self.query('SELECT record_type, record_id, source_text, embedding FROM embeddings')
        try:
            threshold = float(os.getenv('SEMANTIC_THRESHOLD', '0.40'))
            if not math.isfinite(threshold) or not 0.0 <= threshold <= 1.0:
                raise ValueError('threshold must be between zero and one')
        except (TypeError, ValueError):
            threshold = 0.40
        results = []
        norm_query = math.sqrt(sum(value * value for value in query_embedding))
        for row in stored:
            key = (row['record_type'], row['record_id'])
            text = records.get(key)
            if text is None or (allowed and row['record_type'] not in allowed):
                continue
            if row['source_text'] != text:
                continue
            try:
                vector = json.loads(row['embedding'])
            except (TypeError, json.JSONDecodeError):
                continue
            if not self._valid_embedding(vector) or len(vector) != len(query_embedding):
                continue
            norm_vector = math.sqrt(sum(value * value for value in vector))
            score = sum(a * b for a, b in zip(query_embedding, vector)) / (norm_query * norm_vector)
            matched = score >= threshold
            if matched or include_below_threshold:
                results.append({
                    'table': row['record_type'],
                    'record_id': row['record_id'],
                    'text': text,
                    'score': round(score, 4),
                    'matched': matched,
                    'threshold': threshold,
                })
        return sorted(results, key=lambda item: item['score'], reverse=True)[:top_k]
