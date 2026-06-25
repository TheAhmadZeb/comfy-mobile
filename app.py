import json
import os
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode

import requests
from flask import Flask, Response, flash, redirect, render_template, request, url_for
from werkzeug.utils import secure_filename


BASE_DIR = Path(__file__).resolve().parent
WORKFLOWS_DIR = BASE_DIR / "workflows"
JOBS_DIR = BASE_DIR / "jobs"
UPLOADS_DIR = BASE_DIR / "uploads"
JOBS_FILE = JOBS_DIR / "jobs.json"
UI_PREFS_FILE = JOBS_DIR / "workflow_ui.json"

COMFY_BASE_URL = os.environ.get("COMFY_BASE_URL", "http://localhost:8188").rstrip("/")
CLIENT_ID = os.environ.get("COMFY_CLIENT_ID", f"comfy-mobile-{uuid.uuid4()}")

WORKFLOWS_DIR.mkdir(exist_ok=True)
JOBS_DIR.mkdir(exist_ok=True)
UPLOADS_DIR.mkdir(exist_ok=True)

app = Flask(__name__)
app.secret_key = os.environ.get("COMFY_MOBILE_SECRET", "change-this-later")
app.config["MAX_CONTENT_LENGTH"] = 250 * 1024 * 1024


COMMON_KEYS = {
    "text", "prompt", "positive", "negative", "caption", "instruction",
    "query", "subject", "description",
    "seed", "steps", "cfg", "cfg_scale",
    "width", "height", "batch_size",
    "denoise", "strength",
    "sampler_name", "scheduler",
    "fps", "frames", "num_frames", "frame_rate",
    "filename", "image", "video",
    "lora_name", "strength_model", "strength_clip",
    "ckpt_name", "vae_name", "clip_name", "model_name",
    "unet_name", "clip_name1", "clip_name2", "clip_name3"
}


def now_ts():
    return int(time.time())


def comfy_url(path):
    return f"{COMFY_BASE_URL}{path}"


def comfy_get(path, timeout=8, **kwargs):
    return requests.get(comfy_url(path), timeout=timeout, **kwargs)


def comfy_post(path, timeout=60, **kwargs):
    return requests.post(comfy_url(path), timeout=timeout, **kwargs)


def load_jobs():
    if not JOBS_FILE.exists():
        return []
    try:
        return json.loads(JOBS_FILE.read_text())
    except Exception:
        return []


def save_jobs(jobs):
    JOBS_FILE.write_text(json.dumps(jobs[:100], indent=2))


def add_job(job):
    jobs = load_jobs()
    jobs.insert(0, job)
    save_jobs(jobs)


def safe_workflow_name(name):
    name = secure_filename(name)
    if not name.endswith(".json"):
        name += ".json"
    return name


def workflow_path(name):
    return WORKFLOWS_DIR / safe_workflow_name(name)


def list_workflows():
    return sorted([p.name for p in WORKFLOWS_DIR.glob("*.json")])


def load_workflow(name):
    path = workflow_path(name)
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_workflow(name, data):
    path = workflow_path(name)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def load_ui_prefs():
    if not UI_PREFS_FILE.exists():
        return {}
    try:
        return json.loads(UI_PREFS_FILE.read_text())
    except Exception:
        return {}


def save_ui_prefs(prefs):
    UI_PREFS_FILE.write_text(json.dumps(prefs, indent=2))


def workflow_pref_key(name):
    return safe_workflow_name(name)


def control_uid(node_id, input_key):
    return f"{node_id}::{input_key}"


def get_workflow_prefs(name):
    prefs = load_ui_prefs()
    key = workflow_pref_key(name)

    if key not in prefs:
        prefs[key] = {
            "hidden": [],
            "shown": []
        }

    prefs[key].setdefault("hidden", [])
    prefs[key].setdefault("shown", [])

    return prefs, key, prefs[key]


def is_hidden_on_runner(name, node_id, input_key):
    _, _, wf_prefs = get_workflow_prefs(name)
    return control_uid(node_id, input_key) in wf_prefs.get("hidden", [])


def is_forced_on_runner(name, node_id, input_key):
    _, _, wf_prefs = get_workflow_prefs(name)
    return control_uid(node_id, input_key) in wf_prefs.get("shown", [])


def set_control_visibility(name, node_id, input_key, show_on_runner):
    prefs, key, wf_prefs = get_workflow_prefs(name)

    uid = control_uid(node_id, input_key)

    hidden = set(wf_prefs.get("hidden", []))
    shown = set(wf_prefs.get("shown", []))

    if show_on_runner:
        hidden.discard(uid)
        shown.add(uid)
    else:
        shown.discard(uid)
        hidden.add(uid)

    wf_prefs["hidden"] = sorted(hidden)
    wf_prefs["shown"] = sorted(shown)
    prefs[key] = wf_prefs

    save_ui_prefs(prefs)


def is_primitive(value):
    return isinstance(value, (str, int, float, bool)) or value is None


def looks_useful_control(key, value, class_type):
    k = str(key).lower()
    c = (class_type or "").lower()

    if k in COMMON_KEYS:
        return True

    useful_words = [
        "prompt", "text", "caption", "instruction", "query", "subject",
        "seed", "step", "cfg", "width", "height",
        "image", "filename", "frame", "fps", "denoise", "strength",
        "sampler", "scheduler", "model", "vae", "clip", "lora", "unet"
    ]

    if any(word in k for word in useful_words):
        return True

    if any(word in c for word in ["textencode", "text_encode", "cliptext", "qwen", "prompt"]) and isinstance(value, str):
        return True

    return False


def control_group(key, value, class_type):
    k = str(key).lower()
    c = (class_type or "").lower()

    if (
        "prompt" in k
        or k in ["text", "positive", "negative", "caption", "instruction", "query", "subject", "description"]
        or ("textencode" in c and isinstance(value, str))
        or ("qwen" in c and isinstance(value, str))
    ):
        return "prompt"

    if "image" in k or "filename" in k:
        return "image"

    if k in ["seed", "steps", "cfg", "cfg_scale", "sampler_name", "scheduler", "denoise"]:
        return "sampling"

    if k in ["width", "height", "frames", "num_frames", "fps", "frame_rate", "batch_size"]:
        return "size"

    if "model" in k or "clip" in k or "vae" in k or "lora" in k or "unet" in k:
        return "model"

    return "other"


def node_sort_value(node_id):
    text = str(node_id)

    if text.isdigit():
        return (0, int(text))

    cleaned = text.replace(":", ".")
    try:
        return (0, float(cleaned))
    except Exception:
        return (1, text)


def extract_controls(workflow, workflow_name=None):
    controls = []

    for node_id, node in workflow.items():
        if not isinstance(node, dict):
            continue

        node_id = str(node_id)
        class_type = node.get("class_type", "Unknown")
        inputs = node.get("inputs", {})

        if not isinstance(inputs, dict):
            continue

        for key, value in inputs.items():
            if not is_primitive(value):
                continue

            forced = workflow_name and is_forced_on_runner(workflow_name, node_id, key)
            hidden = workflow_name and is_hidden_on_runner(workflow_name, node_id, key)
            useful = looks_useful_control(key, value, class_type)

            if hidden:
                continue

            if not useful and not forced:
                continue

            group = control_group(key, value, class_type)
            value_text = "" if value is None else str(value)
            is_empty_text = isinstance(value, str) and value.strip() == ""

            controls.append({
                "node_id": node_id,
                "class_type": class_type,
                "key": key,
                "value": value,
                "value_type": type(value).__name__,
                "group": group,
                "is_empty_text": is_empty_text,
                "is_forced": bool(forced),
                "is_long_text": isinstance(value, str) and (
                    len(value) > 50
                    or "text" in str(key).lower()
                    or "prompt" in str(key).lower()
                    or "caption" in str(key).lower()
                    or "instruction" in str(key).lower()
                ),
                "is_image": isinstance(value, str) and ("image" in str(key).lower() or "filename" in str(key).lower()),
                "search_blob": f"{node_id} {class_type} {key} {value_text}"
            })

    def sort_key(c):
        group_order = {
            "prompt": 0 if not c.get("is_empty_text") else 1,
            "image": 2,
            "sampling": 3,
            "size": 4,
            "model": 5,
            "other": 6
        }

        return (
            group_order.get(c.get("group"), 9),
            str(c.get("key", "")).lower(),
            node_sort_value(c.get("node_id", ""))
        )

    return sorted(controls, key=sort_key)


def extract_all_editable_inputs(workflow, workflow_name=None):
    nodes = []

    for node_id, node in workflow.items():
        if not isinstance(node, dict):
            continue

        node_id = str(node_id)
        class_type = node.get("class_type", "Unknown")
        inputs = node.get("inputs", {})
        editable = []
        linked = []
        search_parts = [str(node_id), str(class_type)]

        if isinstance(inputs, dict):
            for key, value in inputs.items():
                item = {
                    "key": key,
                    "value": value,
                    "value_type": type(value).__name__,
                    "is_hidden": workflow_name and is_hidden_on_runner(workflow_name, node_id, key),
                    "is_shown": workflow_name and is_forced_on_runner(workflow_name, node_id, key),
                    "auto_detected": is_primitive(value) and looks_useful_control(key, value, class_type),
                    "uid": control_uid(node_id, key)
                }

                search_parts.append(str(key))

                if is_primitive(value):
                    editable.append(item)
                    search_parts.append(str(value))
                else:
                    linked.append(item)

        nodes.append({
            "node_id": node_id,
            "class_type": class_type,
            "editable": editable,
            "linked": linked,
            "search_blob": " ".join(search_parts)
        })

    return sorted(nodes, key=lambda x: node_sort_value(x["node_id"]))


def parse_value(original_value, raw_value):
    if original_value is None:
        if raw_value.strip().lower() in ["none", "null", ""]:
            return None
        return raw_value

    if isinstance(original_value, bool):
        return str(raw_value).lower() in ["true", "1", "yes", "on"]

    if isinstance(original_value, int) and not isinstance(original_value, bool):
        try:
            return int(raw_value)
        except ValueError:
            return original_value

    if isinstance(original_value, float):
        try:
            return float(raw_value)
        except ValueError:
            return original_value

    return raw_value


def apply_form_edits(workflow, form):
    for full_key, raw_value in form.items():
        if not full_key.startswith("value__"):
            continue

        parts = full_key.split("__", 2)
        if len(parts) != 3:
            continue

        _, node_id, input_key = parts

        if node_id not in workflow:
            continue

        inputs = workflow[node_id].get("inputs", {})
        if input_key not in inputs:
            continue

        original = inputs[input_key]
        inputs[input_key] = parse_value(original, raw_value)

    return workflow


def upload_image_to_comfy(file_storage):
    filename = secure_filename(file_storage.filename)
    if not filename:
        return None

    files = {
        "image": (filename, file_storage.stream, file_storage.mimetype or "application/octet-stream")
    }
    data = {
        "overwrite": "true"
    }

    r = comfy_post("/upload/image", files=files, data=data, timeout=120)
    r.raise_for_status()
    result = r.json()

    return result.get("name") or filename


def apply_file_uploads(workflow, files):
    for full_key, file_storage in files.items():
        if not full_key.startswith("file__"):
            continue

        if not file_storage or not file_storage.filename:
            continue

        parts = full_key.split("__", 2)
        if len(parts) != 3:
            continue

        _, node_id, input_key = parts

        if node_id not in workflow:
            continue

        inputs = workflow[node_id].get("inputs", {})
        if input_key not in inputs:
            continue

        uploaded_name = upload_image_to_comfy(file_storage)
        if uploaded_name:
            inputs[input_key] = uploaded_name

    return workflow


def get_history(prompt_id):
    try:
        r = comfy_get(f"/history/{prompt_id}", timeout=15)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return {}


def extract_outputs_from_history(history, prompt_id=None):
    outputs = []

    if prompt_id and prompt_id in history:
        entries = {prompt_id: history[prompt_id]}
    else:
        entries = history if isinstance(history, dict) else {}

    for pid, record in entries.items():
        node_outputs = record.get("outputs", {}) if isinstance(record, dict) else {}

        for node_id, out in node_outputs.items():
            for kind in ["images", "videos", "gifs"]:
                for item in out.get(kind, []) if isinstance(out, dict) else []:
                    filename = item.get("filename")
                    subfolder = item.get("subfolder", "")
                    file_type = item.get("type", "output")

                    if not filename:
                        continue

                    params = {
                        "filename": filename,
                        "subfolder": subfolder,
                        "type": file_type
                    }

                    outputs.append({
                        "prompt_id": pid,
                        "node_id": node_id,
                        "kind": kind,
                        "filename": filename,
                        "subfolder": subfolder,
                        "type": file_type,
                        "url": url_for("comfy_view") + "?" + urlencode(params)
                    })

    return outputs


@app.route("/")
def index():
    status = {
        "online": False,
        "system_stats": None,
        "queue": None,
        "error": None,
        "comfy_url": COMFY_BASE_URL
    }

    try:
        stats = comfy_get("/system_stats", timeout=5)
        status["system_stats"] = stats.json()
        status["online"] = True
    except Exception as e:
        status["error"] = str(e)

    try:
        q = comfy_get("/queue", timeout=5)
        status["queue"] = q.json()
    except Exception:
        pass

    return render_template("index.html", status=status, workflows=list_workflows(), jobs=load_jobs()[:5])


@app.route("/workflows")
def workflows():
    return render_template("workflows.html", workflows=list_workflows())


@app.route("/workflows/upload", methods=["POST"])
def upload_workflow():
    file = request.files.get("workflow")
    if not file or not file.filename:
        flash("No workflow file selected.")
        return redirect(url_for("workflows"))

    name = safe_workflow_name(file.filename)

    try:
        data = json.load(file.stream)
        save_workflow(name, data)
        flash(f"Uploaded workflow: {name}")
    except Exception as e:
        flash(f"Upload failed: {e}")

    return redirect(url_for("workflows"))


@app.route("/workflows/delete/<name>", methods=["POST"])
def delete_workflow(name):
    path = workflow_path(name)
    if path.exists():
        path.unlink()
        flash(f"Deleted {name}")
    return redirect(url_for("workflows"))


@app.route("/workflow/<name>")
def workflow_run_page(name):
    workflow = load_workflow(name)
    controls = extract_controls(workflow, name)

    # Check if this workflow has an Ideogram4PromptBuilderKJ with elements_data
    has_ideogram_canvas = False
    for node_id, node in workflow.items():
        if not isinstance(node, dict):
            continue
        if node.get("class_type") == "Ideogram4PromptBuilderKJ":
            inputs = node.get("inputs", {})
            if "elements_data" in inputs:
                has_ideogram_canvas = True
                break

    return render_template(
        "workflow.html",
        name=safe_workflow_name(name),
        controls=controls,
        has_ideogram_canvas=has_ideogram_canvas
    )


@app.route("/workflow/<name>/run", methods=["POST"])
def run_workflow(name):
    try:
        workflow = load_workflow(name)
        workflow = apply_form_edits(workflow, request.form)
        workflow = apply_file_uploads(workflow, request.files)

        payload = {
            "prompt": workflow,
            "client_id": CLIENT_ID
        }

        r = comfy_post("/prompt", json=payload, timeout=60)
        r.raise_for_status()
        result = r.json()

        prompt_id = result.get("prompt_id")
        add_job({
            "prompt_id": prompt_id,
            "workflow": safe_workflow_name(name),
            "created": now_ts(),
            "status": "queued",
            "raw": result
        })

        flash(f"Queued workflow. Prompt ID: {prompt_id}")
        return redirect(url_for("job_detail", prompt_id=prompt_id))

    except Exception as e:
        flash(f"Failed to queue workflow: {e}")
        return redirect(url_for("workflow_run_page", name=name))


@app.route("/workflow/<name>/nodes", methods=["GET", "POST"])
def nodes(name):
    workflow = load_workflow(name)

    if request.method == "POST":
        workflow = apply_form_edits(workflow, request.form)
        save_workflow(name, workflow)
        flash(f"Saved advanced edits to {name}")
        return redirect(url_for("nodes", name=name))

    node_list = extract_all_editable_inputs(workflow, name)
    return render_template("nodes.html", name=safe_workflow_name(name), nodes=node_list)


@app.route("/jobs")
def jobs():
    all_jobs = load_jobs()
    return render_template("jobs.html", jobs=all_jobs)


@app.route("/jobs/<prompt_id>")
def job_detail(prompt_id):
    history = get_history(prompt_id)
    outputs = extract_outputs_from_history(history, prompt_id)
    return render_template("job_detail.html", prompt_id=prompt_id, history=history, outputs=outputs)


@app.route("/gallery")
def gallery():
    outputs = []

    for job in load_jobs()[:30]:
        pid = job.get("prompt_id")
        if not pid:
            continue

        history = get_history(pid)
        outputs.extend(extract_outputs_from_history(history, pid))

    return render_template("gallery.html", outputs=outputs)


@app.route("/comfy-view")
def comfy_view():
    try:
        r = comfy_get("/view", params=request.args, timeout=60, stream=True)
        return Response(
            r.iter_content(chunk_size=8192),
            status=r.status_code,
            content_type=r.headers.get("content-type", "application/octet-stream")
        )
    except Exception as e:
        return Response(str(e), status=500)


@app.route("/interrupt", methods=["POST"])
def interrupt():
    try:
        comfy_post("/interrupt", timeout=10)
        flash("Sent interrupt request to ComfyUI.")
    except Exception as e:
        flash(f"Interrupt failed: {e}")
    return redirect(url_for("index"))


@app.route("/api/jobs-panel")
def api_jobs_panel():
    jobs_out = []

    try:
        queue = comfy_get("/queue", timeout=5).json()
    except Exception:
        queue = {}

    queue_text = json.dumps(queue) if queue else ""

    running_count = 0
    pending_count = 0

    try:
        running_count = len(queue.get("queue_running", []))
        pending_count = len(queue.get("queue_pending", []))
    except Exception:
        pass

    for job in load_jobs()[:40]:
        prompt_id = job.get("prompt_id")
        workflow = job.get("workflow", "Unknown workflow")
        created = job.get("created")

        status = "queued"
        if prompt_id and prompt_id in queue_text:
            status = "active"

        history = {}
        outputs = []

        if prompt_id:
            history = get_history(prompt_id)
            outputs = extract_outputs_from_history(history, prompt_id)

        if outputs:
            status = "completed"

        try:
            record = history.get(prompt_id, {}) if isinstance(history, dict) else {}
            status_obj = record.get("status", {}) if isinstance(record, dict) else {}
            status_str = json.dumps(status_obj).lower()
            if "error" in status_str or "failed" in status_str:
                status = "failed"
        except Exception:
            pass

        thumb = None
        if outputs:
            for out in outputs:
                if out.get("kind") == "images":
                    thumb = out.get("url")
                    break
            if not thumb:
                thumb = outputs[0].get("url")

        jobs_out.append({
            "prompt_id": prompt_id,
            "workflow": workflow,
            "created": created,
            "status": status,
            "thumb": thumb,
            "outputs_count": len(outputs),
            "detail_url": url_for("job_detail", prompt_id=prompt_id) if prompt_id else url_for("jobs")
        })

    return {
        "active_count": running_count + pending_count,
        "running_count": running_count,
        "pending_count": pending_count,
        "jobs": jobs_out
    }


@app.route("/api/status")
def api_status():
    try:
        stats = comfy_get("/system_stats", timeout=5).json()
        queue = comfy_get("/queue", timeout=5).json()
        return {
            "online": True,
            "comfy": COMFY_BASE_URL,
            "system_stats": stats,
            "queue": queue
        }
    except Exception as e:
        return {
            "online": False,
            "comfy": COMFY_BASE_URL,
            "error": str(e)
        }, 503

@app.route("/workflow/<name>/control/<node_id>/<path:input_key>/hide", methods=["POST"])
def hide_control(name, node_id, input_key):
    set_control_visibility(name, node_id, input_key, False)
    flash(f"Moved {input_key} from node {node_id} to Advanced Nodes.")
    return redirect(request.referrer or url_for("workflow_run_page", name=name))


@app.route("/workflow/<name>/canvas-editor", methods=["GET", "POST"])
def canvas_editor(name):
    workflow = load_workflow(name)

    if request.method == "POST":
        elements_data_raw = request.form.get("elements_data", "[]")
        try:
            elements_data = json.loads(elements_data_raw)
        except json.JSONDecodeError:
            elements_data = []

        # Find the Ideogram4PromptBuilderKJ node and update its elements_data
        for node_id, node in workflow.items():
            if not isinstance(node, dict):
                continue
            if node.get("class_type") == "Ideogram4PromptBuilderKJ":
                inputs = node.get("inputs", {})
                if "elements_data" in inputs:
                    inputs["elements_data"] = json.dumps(elements_data)
                    save_workflow(name, workflow)
                    flash(f"Saved {len(elements_data)} elements to workflow.")
                    return redirect(url_for("workflow_run_page", name=name))

        flash("Could not find Ideogram4PromptBuilderKJ node in this workflow.")
        return redirect(url_for("workflow_run_page", name=name))

    # GET: find the elements_data from the workflow
    elements_data_raw = "[]"
    for node_id, node in workflow.items():
        if not isinstance(node, dict):
            continue
        if node.get("class_type") == "Ideogram4PromptBuilderKJ":
            inputs = node.get("inputs", {})
            raw = inputs.get("elements_data", "[]")
            if isinstance(raw, str):
                elements_data_raw = raw
            break

    return render_template("canvas_editor.html", name=safe_workflow_name(name), elements_data=elements_data_raw)


@app.route("/workflow/<name>/control/<node_id>/<path:input_key>/show", methods=["POST"])
def show_control(name, node_id, input_key):
    set_control_visibility(name, node_id, input_key, True)
    flash(f"Added {input_key} from node {node_id} to the workflow page.")
    return redirect(request.referrer or url_for("nodes", name=name))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8093)
