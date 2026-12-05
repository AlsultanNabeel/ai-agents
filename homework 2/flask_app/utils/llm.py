"""OpenRouter helpers and the resume agent's safe orchestration flow."""

import json
import math
import os
import re
import uuid

import requests

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
EMBEDDING_URL = "https://openrouter.ai/api/v1/embeddings"
DEFAULT_MODEL = os.getenv("CHAT_MODEL") or "nvidia/nemotron-3.5-super-vl:free"
PENDING_ACTIONS = {}


def _valid_vector(vector):
    return (
        isinstance(vector, list)
        and bool(vector)
        and all(isinstance(value, (int, float)) and math.isfinite(value) for value in vector)
        and any(value != 0 for value in vector)
    )


def send_message(user_message, system_prompt="You are a helpful assistant."):
    """Call the configured chat model and return text or a clear error."""
    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key:
        return "⚠️ OPENROUTER_API_KEY is missing from .env."
    model = os.getenv("CHAT_MODEL") or DEFAULT_MODEL
    try:
        response = requests.post(
            OPENROUTER_URL,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"model": model, "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ]},
            timeout=30,
        )
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as error:
        return f"⚠️ Could not reach the chat model: {error}"
    except (ValueError, TypeError) as error:
        return f"⚠️ The chat model returned an unreadable response: {error}"

    if not isinstance(payload, dict):
        return "⚠️ OpenRouter returned an unexpected response format."
    if payload.get("error"):
        error = payload["error"]
        detail = error.get("message", "Unknown API error") if isinstance(error, dict) else str(error)
        return f"⚠️ OpenRouter error: {detail}"
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return "⚠️ OpenRouter returned no answer. Check CHAT_MODEL and try again."
    first_choice = choices[0]
    if not isinstance(first_choice, dict):
        return "⚠️ OpenRouter returned an unexpected answer format."
    model_message = first_choice.get("message") or {}
    if not isinstance(model_message, dict):
        return "⚠️ OpenRouter returned an unexpected answer format."
    content = model_message.get("content")
    if not isinstance(content, str) or not content.strip():
        return "⚠️ OpenRouter returned an empty answer. Check that CHAT_MODEL is an available chat model."
    return content.strip()


def get_embeddings(texts):
    """Fetch a batch of real, non-zero embeddings from OpenRouter."""
    if not texts:
        return []
    api_key = os.getenv("OPENROUTER_API_KEY")
    model = os.getenv("EMBEDDING_MODEL")
    if not api_key or not model:
        raise ValueError("OPENROUTER_API_KEY or EMBEDDING_MODEL is missing from .env")
    response = requests.post(
        EMBEDDING_URL,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={"model": model, "input": texts},
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json()
    try:
        rows = sorted(payload["data"], key=lambda item: item.get("index", 0))
        vectors = [row["embedding"] for row in rows]
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError("OpenRouter returned no embedding") from error
    if len(vectors) != len(texts) or not all(_valid_vector(vector) for vector in vectors):
        raise ValueError("OpenRouter returned an empty, zero, or invalid embedding")
    return vectors


def get_embedding(text):
    """Fetch one embedding through the same validation path as a batch."""
    return get_embeddings([text])[0]


class ApprovalRequired(Exception):
    """A destructive allowlisted action needs the user's explicit approval."""

    def __init__(self, action, description):
        super().__init__(description)
        self.action = action
        self.description = description


def execute_write_action(db, action, approved=False):
    """The only place that writes resume data; destructive writes require approval."""
    if isinstance(action, str):
        try:
            action = json.loads(action)
        except json.JSONDecodeError:
            return "Invalid action."
    if not isinstance(action, dict):
        return "Invalid action."

    operation = action.get("operation")
    if operation == "add_skill":
        name = action.get("name")
        experience_id = action.get("experience_id")
        level = action.get("skill_level", 5)
        if not isinstance(name, str) or not name.strip():
            return "Invalid skill name."
        if type(experience_id) is not int or experience_id <= 0:
            return "Invalid experience ID."
        if type(level) is not int or not 1 <= level <= 10:
            return "Skill level must be between 1 and 10."
        if not db.query("SELECT experience_id FROM experiences WHERE experience_id = ?", (experience_id,)):
            return "Experience not found."
        db.query(
            "INSERT INTO skills (experience_id, name, skill_level) VALUES (?, ?, ?)",
            (experience_id, name.strip(), level),
        )
        status = db.syncEmbeddings(embedder=get_embedding)
        skill_id = db.query(
            "SELECT skill_id FROM skills WHERE experience_id=? AND name=? ORDER BY skill_id DESC LIMIT 1",
            (experience_id, name.strip()),
        )
        indexed = bool(skill_id and db.query(
            "SELECT embedding_id FROM embeddings WHERE record_type='skills' AND record_id=?",
            (skill_id[0]['skill_id'],),
        ))
        if not indexed or status['failures']:
            return f"Added {name.strip()}, but its search embedding could not be updated. The app will retry on restart."
        return f"Added {name.strip()} to your skills."

    if operation == "delete_skill":
        skill_id = action.get("skill_id")
        if type(skill_id) is not int or skill_id <= 0:
            return "Invalid skill ID."
        rows = db.query(
            """SELECT s.skill_id, s.name, s.experience_id, e.name AS experience_name
               FROM skills s LEFT JOIN experiences e ON e.experience_id=s.experience_id
               WHERE s.skill_id=?""", (skill_id,),
        )
        if not rows:
            return "Skill not found."
        row = rows[0]
        frozen = {
            "operation": "delete_skill", "skill_id": row["skill_id"],
            "name": row["name"], "experience_id": row["experience_id"],
            "experience_name": row["experience_name"],
        }
        if not approved:
            where = f" from '{row['experience_name']}'" if row["experience_name"] else ""
            raise ApprovalRequired(frozen, f"This will delete skill '{row['name']}'{where}. Reply yes or no.")
        if action != frozen:
            return "The skill details changed. Nothing was deleted; please make the request again."
        db.query("DELETE FROM skills WHERE skill_id=?", (skill_id,))
        db.deleteEmbedding("skills", skill_id)
        return f"Deleted skill '{row['name']}'."

    if operation == "delete_all_skills":
        current_ids = [row["skill_id"] for row in db.query("SELECT skill_id FROM skills ORDER BY skill_id")]
        frozen = {"operation": "delete_all_skills", "skill_ids": current_ids}
        if not approved:
            raise ApprovalRequired(frozen, f"This will delete all {len(current_ids)} skills. Reply yes or no.")
        if action != frozen:
            return "The skill list changed. Nothing was deleted; please make the request again."
        db.query("DELETE FROM skills")
        db.query("DELETE FROM embeddings WHERE record_type='skills'")
        return f"Deleted {len(current_ids)} skills."

    return "Operation not supported."


def _resolve_pending(db, message, client_id, request_id):
    pending = PENDING_ACTIONS.get(client_id)
    if not pending:
        return None
    answer = re.sub(r"[.!?،,؛]+$", "", message.strip().casefold()).strip()
    if answer in {"yes", "y", "نعم", "اه", "أيوه", "ايوه"}:
        PENDING_ACTIONS.pop(client_id, None)
        try:
            outcome = execute_write_action(db, pending, approved=True)
        except Exception as error:
            outcome = f"The approved action failed safely: {error}"
        print(f"[TRACE {request_id}] route=approval reason=explicit yes steps=execute frozen action approval=approved outcome={outcome}")
        return outcome
    if answer in {"no", "n", "لا", "لأ"}:
        PENDING_ACTIONS.pop(client_id, None)
        print(f"[TRACE {request_id}] route=approval reason=explicit no steps=none approval=cancelled outcome=no change")
        return "Cancelled. Nothing was changed."
    if answer in {"maybe", "hmm", "not sure", "مش متأكدة", "يمكن", "محتارة"}:
        print(f"[TRACE {request_id}] route=approval reason=unclear answer steps=none approval=waiting outcome=await yes or no")
        return "I haven't changed anything. Please reply yes or no to the action shown."
    # A new request cancels the stale approval before it is processed.
    PENDING_ACTIONS.pop(client_id, None)
    print(f"[TRACE {request_id}] route=approval reason=subject changed steps=cancel pending action approval=cancelled outcome=process new request")
    return None


def _find_skill_delete_action(db, message):
    lower = message.casefold()
    destructive = any(verb in lower for verb in (
        "delete", "remove", "erase", "clear", "wipe", "clean up", "clean out", "empty",
        "احذف", "امسح", "شيل", "فضّي", "فضي",
    ))
    all_request = destructive and any(phrase in lower for phrase in (
        "clean up my skills", "clean up the skills", "skills so the list is empty",
        "make my skills list empty", "clear all skills", "remove all skills", "delete all skills",
        "clear my skills", "wipe my skills", "empty my skills", "all of my skills",
        "خلّي قائمة المهارات فاضية", "امسح كل المهارات", "احذف كل المهارات",
    ))
    all_request = all_request or (
        destructive and "skill" in lower
        and any(term in lower for term in ("all", "empty", "list is empty", "list empty"))
    )
    if all_request:
        ids = [row["skill_id"] for row in db.query("SELECT skill_id FROM skills ORDER BY skill_id")]
        return {"operation": "delete_all_skills", "skill_ids": ids}
    if not destructive:
        return None
    skills = db.query(
        """SELECT s.skill_id, s.name, s.experience_id, e.name AS experience_name
           FROM skills s LEFT JOIN experiences e ON e.experience_id=s.experience_id"""
    )
    matches = [row for row in skills if row["name"].casefold() in lower]
    if not matches:
        return None
    # If the user named an experience, require the matching skill in that experience.
    contextual = [row for row in matches if row["experience_name"] and row["experience_name"].casefold() in lower]
    if len(matches) > 1 and not contextual:
        return {"operation": "ambiguous_delete", "names": sorted({row['name'] for row in matches})}
    selected = contextual[0] if contextual else matches[0]
    return {
        "operation": "delete_skill", "skill_id": selected["skill_id"],
        "name": selected["name"], "experience_id": selected["experience_id"],
        "experience_name": selected["experience_name"],
    }


def _find_add_skill_action(db, message):
    match = re.search(r"\b(?:add|insert)\s+(.+?)\s+(?:to|in|into)\s+(.+?)(?:\s+at\s+level\s+(\d+))?\s*[.!?]*$", message, re.I)
    if not match:
        return None
    skill_name = match.group(1).strip(" .,!?'\"")
    destination_text = match.group(2).strip(" .,!?'\"")
    experiences = db.query("SELECT experience_id, name FROM experiences ORDER BY length(name) DESC")
    target = next((row for row in experiences if row["name"].casefold() in destination_text.casefold()), None)
    if not skill_name or not target:
        return None
    return {
        "operation": "add_skill", "name": skill_name,
        "experience_id": target["experience_id"],
        "skill_level": int(match.group(3) or 5),
    }


def _format_search_results(results, include_status=False):
    lines = []
    for item in results:
        status = ""
        if include_status:
            if item.get("matched", True):
                status = ", matched"
            else:
                status = f", below threshold {item.get('threshold', 0.40):.2f}"
        lines.append(
            f"{item['table']} #{item['record_id']}: {item['text']} "
            f"(score {item['score']:.4f}{status})"
        )
    return "\n".join(lines)


def _handle_read_question(db, message):
    lower = message.casefold()
    exact_list = any(phrase in lower for phrase in ("list all", "show all", "all my"))
    exact_count = any(phrase in lower for phrase in ("how many", "count", "كم"))
    if "skill" in lower and (exact_list or exact_count):
        rows = db.query("SELECT name, skill_level FROM skills ORDER BY skill_id")
        if exact_count:
            return f"You have {len(rows)} skills."
        return "Your skills: " + ", ".join(f"{row['name']} ({row['skill_level']}/10)" for row in rows)
    if "position" in lower and (exact_list or exact_count):
        rows = db.query("SELECT title FROM positions ORDER BY position_id")
        if exact_count:
            return f"You have {len(rows)} positions."
        return "Your positions: " + ", ".join(row["title"] for row in rows)
    if "experience" in lower and exact_count:
        rows = db.query("SELECT name FROM experiences ORDER BY experience_id")
        return f"You have {len(rows)} experiences."
    return None


def process_chat_request(db, message, client_id="default", request_id=None):
    """Route exact reads, semantic searches and allowlisted writes with a trace."""
    request_id = request_id or uuid.uuid4().hex[:8]
    message = (message or "").strip()
    if not message:
        return "Please enter a question."
    pending_reply = _resolve_pending(db, message, client_id, request_id)
    if pending_reply is not None:
        return pending_reply
    confirmation = re.sub(r"[.!?،,؛]+$", "", message.casefold()).strip()
    if confirmation in {"yes", "y", "no", "n", "نعم", "اه", "أيوه", "ايوه", "لا", "لأ"}:
        print(f"[TRACE {request_id}] route=approval reason=no pending action steps=none approval=none outcome=no change")
        return "There is no pending action to approve or cancel. Nothing was changed."

    try:
        action = _find_skill_delete_action(db, message)
        if action:
            if action.get("operation") == "ambiguous_delete":
                choices = ", ".join(action["names"])
                print(f"[TRACE {request_id}] route=write reason=ambiguous target steps=none approval=none outcome=asked for clarification")
                return f"I found more than one matching skill ({choices}). Tell me which experience it belongs to; nothing was changed."
            try:
                execute_write_action(db, action)
            except ApprovalRequired as pending:
                PENDING_ACTIONS[client_id] = pending.action
                print(f"[TRACE {request_id}] route=write reason=destructive request steps=propose allowed action approval=waiting outcome={pending.description}")
                return pending.description
        elif any(verb in message.casefold() for verb in ("delete", "remove", "erase", "clear", "wipe", "clean up", "empty", "احذف", "امسح", "شيل")) and "skill" in message.casefold():
            print(f"[TRACE {request_id}] route=write reason=destructive request but target is unclear steps=none approval=none outcome=no change")
            return "I couldn't identify the skill to change. Nothing was changed; please name the skill and its experience."

        action = _find_add_skill_action(db, message)
        if action:
            outcome = execute_write_action(db, action)
            print(f"[TRACE {request_id}] route=write reason=add request steps=add_skill approval=none outcome={outcome}")
            return outcome

        read_answer = _handle_read_question(db, message)
        if read_answer is not None:
            print(f"[TRACE {request_id}] route=Database Read Expert reason=exact count/list request steps=read-only SQL approval=none outcome=answered from database")
            return read_answer

        lower = message.casefold()
        if "what did i do" in lower and any(term in lower for term in ("msu", "michigan state")):
            print(f"[TRACE {request_id}] route=two-step reason=abbreviation needs entity resolution steps=1 semantic institution search")
            found = db.semanticSearch(message, record_types=["institutions"])
            if not found:
                print(f"[TRACE {request_id}] steps=2 skipped approval=none outcome=not found")
                return "I couldn't find a matching institution in the resume."
            institution = db.query("SELECT name FROM institutions WHERE inst_id=?", (found[0]["record_id"],))[0]
            related = db.query(
                """SELECT p.title, e.name AS experience, e.description
                   FROM positions p LEFT JOIN experiences e ON e.position_id=p.position_id
                   WHERE p.inst_id=? ORDER BY p.position_id, e.experience_id""",
                (found[0]["record_id"],),
            )
            summary = "; ".join(
                f"{row['title']}: {row['experience']} — {row['description']}"
                for row in related
            ) or "No positions or experiences are listed."
            print(f"[TRACE {request_id}] steps=2 exact lookup using institution #{found[0]['record_id']} approval=none outcome=answered")
            return f"At {institution['name']}: {summary}"

        if any(term in lower for term in ("skill", "skills", "ai")):
            record_types = ["skills"]
            reason = "skill category or fuzzy skill wording"
        elif any(term in lower for term in ("msu", "university", "experience", "harvard")):
            record_types = ["institutions", "positions", "experiences"]
            reason = "abbreviation or meaning-based resume search"
        else:
            record_types = ["institutions", "positions", "experiences", "skills"]
            reason = "meaning-based resume question"
        try:
            ranked = db.semanticSearch(message, record_types=record_types, include_below_threshold=True)
            results = [item for item in ranked if item.get('matched', True)]
        except Exception as error:
            print(f"[TRACE {request_id}] route=semantic reason={reason} steps=embedding/search failed approval=none outcome=honest error")
            return f"I couldn't complete the meaning-based search because the embedding request failed: {error}"
        trace_results = _format_search_results(ranked, include_status=True) if ranked else "no indexed candidates"
        print(f"[TRACE {request_id}] route=Semantic Search Expert reason={reason} steps=embed, cosine-rank approval=none candidates={trace_results}")
        if not results:
            return "I couldn't find a matching record in the resume."
        return "I found these matching resume records:\n" + _format_search_results(results)
    except Exception as error:
        print(f"[TRACE {request_id}] route=error reason=handled safely steps=none approval=none outcome={error}")
        return "I couldn't complete that request safely. Please try again."


def handle_ai_chat_request(db, role, message):
    """Compatibility entry point retained for existing imports."""
    if role == "Orchestrator" or role is None:
        return process_chat_request(db, message)
    if role == "Semantic Search Expert":
        try:
            results = db.semanticSearch(message)
        except Exception as error:
            return f"Meaning-based search failed: {error}"
        return _format_search_results(results) if results else "No relevant information found."
    if role == "Database Read Expert":
        return _handle_read_question(db, message) or "I couldn't answer that exact database question."
    return "That operation is not available."
