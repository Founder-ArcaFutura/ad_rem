import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from contextlib import closing, ExitStack
from http.client import HTTPConnection

from ad_rem_workflows.studio_server import create_server


class StudioServiceTest(unittest.TestCase):
    def test_plugin_template_validation_approval_and_run(self):
        with TemporaryDirectory() as directory, create_server(
            Path(directory) / "studio.sqlite", plugins=("ad_rem_workflows.script_plugin",)
        ) as server, ExitStack() as cleanup:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            cleanup.callback(worker.join, 2)
            cleanup.callback(server.shutdown)
            origin = f"http://127.0.0.1:{server.server_port}"

            def api(route, body=None, *, status=200):
                with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as client:
                    client.request("GET" if body is None else "POST", "/api/" + route,
                                   body=json.dumps(body) if body is not None else None,
                                   headers={"Origin": origin, "Content-Type": "application/json"})
                    response = client.getresponse()
                    data = json.loads(response.read())
                    self.assertEqual(response.status, status, data)
                    return data

            self.assertIn("example.script", [module["id"] for module in api("catalog")])
            templates = {item["name"]: item["graph"] for item in api("templates")}
            graph = templates["project_briefing"]
            graph["nodes"]["script"] = {
                "module": ["example.script", 1], "inputs": {"front": ["scope", "front"]},
            }
            graph["nodes"]["obligations"]["inputs"]["front"] = ["script", "front"]
            self.assertIn("script", api("validate", {"graph": graph})["order"])
            preview = api("preview", {"graph": graph})
            self.assertEqual(preview["outputs"]["context"]["scope"], "AWS")
            self.assertEqual(api("workflows"), [])
            proposal = api("proposals", {"workflow": "test", "base_version": 0, "graph": graph})
            self.assertIn("approval", api("approve", proposal, status=422)["error"])
            self.assertEqual(api("approve", {**proposal, "approved": True})["version"], 1)
            self.assertEqual(api("workflows/test/1"), graph)
            run = api("runs", {"workflow": "test", "version": 1})
            self.assertEqual(api("runs/" + run["id"])["result"], preview)
