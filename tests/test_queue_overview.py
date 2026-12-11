import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from karton.core.inspect import KartonQueue
from karton.core.task import TaskState


class QueueOverviewTest(unittest.TestCase):
    def test_queue_counts_do_not_load_tasks(self) -> None:
        backend = Mock()
        queues = {
            "worker": KartonQueue(
                bind=Mock(filters=[], version="1", service_version=None),
                replicas=1,
                state=Mock(backend=backend),
                pending_task_uids=["a", "b"],
                crashed_task_uids=["c"],
            )
        }
        template_dir = (
            Path(__file__).resolve().parents[1] / "karton" / "dashboard" / "templates"
        )
        environment = Environment(
            loader=FileSystemLoader(template_dir), undefined=StrictUndefined
        )
        environment.globals.update(
            url_for=lambda endpoint, **_: "/" + endpoint,
            get_flashed_messages=list,
        )
        backend.get_tasks.return_value = [
            SimpleNamespace(status=status)
            for status in (TaskState.STARTED, TaskState.STARTED, TaskState.CRASHED)
        ]

        page = environment.get_template("index.html").render(queues=queues)

        self.assertIn('<span class="badge bg-warning">2</span>', page)
        self.assertIn(">1</a>", page)
        backend.get_tasks.assert_not_called()
