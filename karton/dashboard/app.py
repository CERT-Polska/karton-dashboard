import json
import logging
import os
import re
import textwrap
import threading
import unicodedata
from collections import defaultdict
from datetime import datetime
from itertools import product
from operator import itemgetter
from pathlib import Path
from typing import Any
from urllib.parse import quote

import mistune  # type: ignore
from flask import (
    Blueprint,
    Flask,
    abort,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    send_from_directory,
)
from flask.typing import ResponseReturnValue
from flask.wrappers import Response
from karton.core import RemoteResource
from karton.core.backend.base import KartonBind, KartonExternalServiceInfo
from karton.core.base import KartonBase
from karton.core.inspect import KartonAnalysis, KartonQueue, KartonState
from karton.core.task import Task, TaskData, TaskPriority, TaskState
from prometheus_client import (  # type: ignore
    CONTENT_TYPE_LATEST,
    GC_COLLECTOR,
    PLATFORM_COLLECTOR,
    PROCESS_COLLECTOR,
    REGISTRY,
    Gauge,
    generate_latest,
)
from werkzeug.datastructures import Headers

from .__version__ import __version__
from .graph import KartonGraph

# Disable default collector metrics
# https://prometheus.github.io/client_python/collector/
if os.environ.get("PROMETHEUS_UNREGISTER_DCMS"):
    REGISTRY.unregister(GC_COLLECTOR)
    REGISTRY.unregister(PLATFORM_COLLECTOR)
    REGISTRY.unregister(PROCESS_COLLECTOR)

logging.basicConfig(level=logging.INFO)


class KartonDashboard(KartonBase):
    identity = "karton.dashboard"
    version = __version__


karton = KartonDashboard()

base_path = karton.config.get("dashboard", "base_path", fallback="")

app_path = Path(__file__).parent
static_folder = app_path / "static"
graph_folder = app_path / "graph"
app = Flask(__name__, static_folder=None)
blueprint = Blueprint(
    "dashboard", __name__, template_folder=str(app_path / "templates")
)


markdown = mistune.create_markdown(
    escape=True,
    renderer="html",
    plugins=["url", "strikethrough", "footnotes", "table"],
)


def find_task_resource(
    task: Task,
    bucket: str,
    resource_uid: str,
) -> RemoteResource | None:
    for resource in task.iterate_resources():
        if (
            isinstance(resource, RemoteResource)
            and resource.bucket == bucket
            and resource.uid == resource_uid
        ):
            return resource
    return None


class ResourceView:
    def __init__(self, resource: RemoteResource) -> None:
        self._resource = resource

    @property
    def bucket(self) -> str | None:
        return self._resource.bucket

    @property
    def uid(self) -> str:
        return self._resource.uid

    @property
    def name(self) -> str:
        return self._resource.name

    @property
    def size(self) -> int:
        return self._resource.size

    @property
    def sha256(self) -> str | None:
        return self._resource.sha256


class TaskView:
    """
    All problems in computer science can be solved by another
    layer of indirection.
    """

    def __init__(self, task: Task) -> None:
        self._task = task

    @property
    def headers(self) -> dict[str, Any]:
        return self._task.headers

    @property
    def task_uid(self):
        return self._task.task_uid

    @property
    def uid(self) -> str:
        return self._task.uid

    @property
    def parent_uid(self) -> str | None:
        return self._task.parent_uid

    @property
    def root_uid(self) -> str:
        return self._task.root_uid

    @property
    def priority(self) -> TaskPriority:
        return self._task.priority

    @property
    def status(self) -> TaskState:
        return self._task.status

    @property
    def payload(self) -> dict[str, Any]:
        return self._task.payload

    @property
    def payload_persistent(self) -> dict[str, Any]:
        return self._task.payload_persistent

    @property
    def error(self) -> list[str] | None:
        return self._task.error

    @property
    def last_update(self) -> datetime:
        return datetime.fromtimestamp(self._task.last_update)

    @property
    def last_update_delta(self) -> str:
        return pretty_delta(self.last_update)

    def to_dict(self) -> TaskData:
        return self._task.to_dict()

    def to_json(self, indent=None) -> str:
        return self._task.serialize(indent=indent)


class QueueView:
    def __init__(self, queue: KartonQueue) -> None:
        self._queue = queue

    def to_dict(self) -> dict[str, Any]:
        tasks = sorted(
            self._queue.pending_tasks, key=lambda t: t.last_update, reverse=True
        )
        crashed = sorted(
            self._queue.crashed_tasks, key=lambda t: t.last_update, reverse=True
        )

        return {
            "identity": self._queue.bind.identity,
            "filters": self._queue.bind.filters,
            "description": self._queue.bind.info,
            "persistent": self._queue.bind.persistent,
            "version": self._queue.bind.version,
            "replicas": self._queue.online_consumers_count,
            "service_version": self._queue.bind.service_version,
            "tasks": [task.uid for task in tasks],
            "crashed": [task.uid for task in crashed],
        }


class AnalysisView:
    def __init__(self, analysis: KartonAnalysis) -> None:
        self._analysis = analysis

    def to_dict(self) -> dict[str, Any]:
        return {
            "uid": self._analysis.root_uid,
            "queues": {
                queue_name: [TaskView(task).to_dict() for task in queue.pending_tasks]
                for queue_name, queue in self._analysis.pending_queues.items()
            },
        }


def pretty_delta(dt: datetime) -> str:
    diff = datetime.now() - dt
    seconds_diff = int(diff.total_seconds())
    if seconds_diff < 180:
        return f"{seconds_diff} seconds ago"
    minutes_diff = seconds_diff // 60
    if minutes_diff < 180:
        return f"{minutes_diff} minutes ago"
    hours_diff = minutes_diff // 60
    return f"{hours_diff} hours ago"


@app.template_filter("is_tombstone")
def is_tombstone(bind: KartonBind) -> bool:
    """
    Detect a queue-deletion tombstone emitted by karton-core
    (:py:func:`karton.core.backend.base.make_tombstone_bind`, put in place of
    the regular bind by ``mark_bind_for_deletion``): a non-persistent bind
    with no filters.

    Tombstoned queues don't receive new tasks and are eventually removed
    by Karton System garbage collector along with their remaining tasks.
    """
    return not bind.persistent and not bind.filters


@app.template_filter("render_description")
def render_description(description) -> str | None:
    if not description:
        return None
    return markdown(textwrap.dedent(description))


@app.template_filter("parse_resource")
def parse_resource(resource_candidate) -> ResourceView | None:
    if isinstance(resource_candidate, RemoteResource):
        return ResourceView(resource_candidate)
    return None


@app.template_filter("render_timestamp")
def render_timestamp(timestamp) -> str:
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")


@app.template_filter("filesize")
def filesize(size: int | None) -> str:
    """Format bytes as human-readable string (B, KiB, MiB, GiB, ...)."""
    if size is None:
        return "N/A"
    s = float(size)

    units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"]
    idx = 0
    while s >= 1024 and idx < len(units) - 1:
        s /= 1024.0
        idx += 1

    # Format: no decimals for bytes, trim trailing zeros for others
    if units[idx] == "B":
        return f"{int(s)} {units[idx]}"
    out = f"{s:.2f}".rstrip("0").rstrip(".")
    return f"{out} {units[idx]}"


def get_xrefs(root_uid) -> list[tuple[str, str]]:
    if not karton.config.has_option("dashboard", "xrefs"):
        return []
    xrefs = json.loads(karton.config.get("dashboard", "xrefs"))
    return sorted(
        (
            (label, url_template.format(root_uid=root_uid))
            for label, url_template in xrefs.items()
        ),
        key=itemgetter(0),
    )


karton_logs = Gauge("karton_logs", "Pending logs")
karton_tasks = Gauge("karton_tasks", "Pending tasks", ("name", "priority", "status"))
karton_replicas = Gauge("karton_replicas", "Replicas", ("name", "version"))
karton_metrics = Gauge("karton_metrics", "Metrics", ("metric", "name"))

varz_lock = threading.Lock()


@blueprint.route("/varz", methods=["GET"])
def varz() -> ResponseReturnValue:
    """Update and get prometheus metrics"""

    # Allow only one thread to enter this function
    if not varz_lock.acquire(blocking=False):
        return make_response(
            jsonify({"error": "Previous vars collection is in a process"}),
            429,
        )

    try:
        state = KartonState(karton.backend)

        # Clear the metrics completely to account for disappearing queues
        karton_tasks.clear()
        karton_replicas.clear()
        karton_metrics.clear()

        for queue in state.queues.values():
            safe_name = re.sub("[^a-z0-9]", "_", queue.bind.identity.lower())
            task_infos: dict[tuple[str, TaskPriority, TaskState], int] = defaultdict(
                int
            )
            for task in queue.tasks:
                task_infos[(safe_name, task.priority, task.status)] += 1

            # set the default of active queues to 0 to avoid gaps in graphs
            for priority, status in product(TaskPriority, TaskState):
                karton_tasks.labels(safe_name, priority.value, status.value).set(0)

            for (name, priority, status), count in task_infos.items():
                karton_tasks.labels(name, priority.value, status.value).set(count)

            karton_replicas.labels(safe_name, queue.bind.version).set(queue.replicas)

        for metric, values in state.backend.get_all_metrics().items():
            for identity, value in values.items():
                metric_name = metric.value.removeprefix("karton.metrics.")
                karton_metrics.labels(metric_name, identity).set(value)

        return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)
    finally:
        varz_lock.release()


@blueprint.route("/static/<path:path>", methods=["GET"])
def static(path: str) -> ResponseReturnValue:
    return send_from_directory(static_folder, path)


@blueprint.route("/", methods=["GET"])
def get_queues() -> ResponseReturnValue:
    state = KartonState(karton.backend)
    return render_template("index.html", queues=state.queues)


@blueprint.route("/services", methods=["GET"])
def get_services() -> ResponseReturnValue:
    aggregated_services: dict[tuple[str, str, str], list[KartonExternalServiceInfo]] = (
        defaultdict(list)
    )
    online_services = karton.backend.get_online_services()
    for service in online_services:
        # We need None -> "" because keys are sorted
        aggregated_services[
            (
                service.identity,
                service.karton_version or "",
                service.service_version or "",
            )
        ].append(service)
    return render_template("services.html", services=aggregated_services)


@blueprint.route("/api/queues", methods=["GET"])
def get_queues_api() -> ResponseReturnValue:
    state = KartonState(karton.backend)
    return jsonify(
        {
            identity: QueueView(queue).to_dict()
            for identity, queue in state.queues.items()
        }
    )


@blueprint.route("/<queue_name>/restart_crashed", methods=["POST"])
def restart_crashed_queue_tasks(queue_name) -> ResponseReturnValue:
    state = KartonState(karton.backend)
    queue = state.binds.get(queue_name)
    if not queue:
        return jsonify({"error": "Queue doesn't exist"}), 404

    karton.backend.restart_queue_crashed_tasks(queue_name)
    return redirect(request.referrer)


@blueprint.route("/<queue_name>/cancel_crashed", methods=["POST"])
def cancel_crashed_queue_tasks(queue_name) -> ResponseReturnValue:
    state = KartonState(karton.backend)
    queue = state.binds.get(queue_name)
    if not queue:
        return jsonify({"error": "Queue doesn't exist"}), 404

    karton.backend.cancel_queue_tasks(queue_name, "crashed")
    return redirect(request.referrer)


@blueprint.route("/<queue_name>/cancel_pending", methods=["POST"])
def cancel_pending_queue_tasks(queue_name) -> ResponseReturnValue:
    state = KartonState(karton.backend)
    queue = state.binds.get(queue_name)
    if not queue:
        return jsonify({"error": "Queue doesn't exist"}), 404

    karton.backend.cancel_queue_tasks(queue_name, "pending")
    return redirect(request.referrer)


@blueprint.route("/restart_task/<task_id>/restart", methods=["POST"])
def restart_task(task_id) -> ResponseReturnValue:
    task = karton.backend.get_task(task_id)
    if not task:
        return jsonify({"error": "Task doesn't exist"}), 404

    karton.backend.restart_task(task)
    return redirect(request.referrer)


@blueprint.route("/cancel_task/<task_id>/cancel", methods=["POST"])
def cancel_task(task_id) -> ResponseReturnValue:
    task = karton.backend.get_task(task_id)
    if not task:
        return jsonify({"error": "Task doesn't exist"}), 404

    karton.backend.cancel_task(task)
    return redirect(request.referrer)


@blueprint.route("/queue/<queue_name>", methods=["GET"])
def get_queue(queue_name) -> ResponseReturnValue:
    state = KartonState(karton.backend)
    queue = state.queues.get(queue_name)
    if not queue:
        return jsonify({"error": "Queue doesn't exist"}), 404

    return render_template("queue.html", name=queue_name, queue=queue)


@blueprint.route("/queue/<queue_name>/crashed", methods=["GET"])
def get_crashed_queue(queue_name) -> ResponseReturnValue:
    state = KartonState(karton.backend)
    queue = state.queues.get(queue_name)
    if not queue:
        return jsonify({"error": "Queue doesn't exist"}), 404

    return render_template("crashed.html", name=queue_name, queue=queue)


@blueprint.route("/api/queue/<queue_name>", methods=["GET"])
def get_queue_api(queue_name) -> ResponseReturnValue:
    state = KartonState(karton.backend)
    queue = state.queues.get(queue_name)
    if not queue:
        return jsonify({"error": "Queue doesn't exist"}), 404
    return jsonify(QueueView(queue).to_dict())


@blueprint.route("/task/<task_id>", methods=["GET"])
def get_task(task_id) -> ResponseReturnValue:
    task = karton.backend.get_task(task_id)
    if not task:
        return jsonify({"error": "Task doesn't exist"}), 404

    return render_template(
        "task.html", task=TaskView(task), xrefs=get_xrefs(task.root_uid)
    )


@blueprint.route("/api/task/<task_id>", methods=["GET"])
def get_task_api(task_id) -> ResponseReturnValue:
    task = karton.backend.get_task(task_id)
    if not task:
        return jsonify({"error": "Task doesn't exist"}), 404
    return jsonify(TaskView(task).to_dict())


@blueprint.route("/analysis/<root_id>", methods=["GET"])
def get_analysis(root_id) -> ResponseReturnValue:
    state = KartonState(karton.backend)
    analysis = state.get_analysis(root_id)
    if not analysis.tasks:
        return jsonify({"error": "Analysis doesn't exist"}), 404

    return render_template(
        "analysis.html", analysis=analysis, xrefs=get_xrefs(analysis.root_uid)
    )


@blueprint.route("/api/analysis/<root_id>", methods=["GET"])
def get_analysis_api(root_id) -> ResponseReturnValue:
    state = KartonState(karton.backend)
    analysis = state.get_analysis(root_id)
    if not analysis.tasks:
        return jsonify({"error": "Analysis doesn't exist"}), 404

    return jsonify(AnalysisView(analysis).to_dict())


@blueprint.route("/graph", methods=["GET"])
def get_graph() -> ResponseReturnValue:
    return render_template("graph.html")


@blueprint.route("/graph/generate", methods=["GET"])
def generate_graph() -> ResponseReturnValue:
    state = KartonState(karton.backend)
    graph = KartonGraph(state)
    raw_graph = graph.generate_graph()

    return raw_graph


def content_disposition_headers(download_name: str) -> Headers:
    # We can't use send_file, because we iterate the response
    # But we can borrow a chunk of code from werkzeug.utils
    headers = Headers()
    if download_name.isascii():
        names = {"filename": download_name}
    else:
        simple = unicodedata.normalize("NFKD", download_name)
        simple = simple.encode("ascii", "ignore").decode("ascii")
        # safe = RFC 5987 attr-char
        quoted = quote(download_name, safe="!#$&+-.^_`|~")
        names = {"filename": simple, "filename*": f"UTF-8''{quoted}"}
    headers.set("Content-Disposition", "attachment", **names)
    return headers


@blueprint.route(
    "/resource/download/<task_id>/<bucket>/<resource_uid>",
    methods=["GET"],
)
def download_resource(task_id, bucket, resource_uid) -> ResponseReturnValue:
    task = karton.backend.get_task(task_id)
    if not task:
        abort(404)

    resource = find_task_resource(task, bucket, resource_uid)
    if not resource:
        abort(404)

    stream = karton.backend.iter_download_resource(resource)
    return Response(
        stream,
        mimetype="application/octet-stream",
        headers=content_disposition_headers(resource.sha256 or resource.name),
    )


app.register_blueprint(blueprint, url_prefix=base_path)
