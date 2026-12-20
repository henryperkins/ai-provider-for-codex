#!/usr/bin/env python3
"""Exercise the installed ZIP's PHP and Python with real CLI processes and a fixed HTTPS backend."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

WP = Path("/tmp/wordpress")
PLUGIN = WP / "wp-content/plugins/scriptorium-ai-provider-for-codex"
sys.path.insert(0, str(PLUGIN / "sidecar/app"))
import main  # noqa: E402

sys.path.insert(0, "/harness")
import delivery  # noqa: E402
from delivery import probe  # noqa: E402


def run():
    if Path(main.__file__) != PLUGIN / "sidecar/app/main.py" or main is not probe.main:
        raise RuntimeError("Expected the installed sidecar")
    version = probe.binary_version(os.environ["CODEX_BRIDGE_TEST"])
    wp = ["wp", f"--path={WP}", "--user=reviewer"]
    actor = int(subprocess.check_output([*wp, "user", "get", "reviewer", "--field=ID"], timeout=20))
    main.CODEX_BIN = "/codex/codex"
    main.AUTH_TOKEN = "inert-consumer-fixture"
    main.JsonRpcSession = probe.ObservingSession
    main.REQUEST_TIMEOUT, main.TURN_TIMEOUT = 30, 60
    requests = []
    replies = []
    snapshots = []

    class Observer(main.RuntimeHandler):
        def _read_json_body(self):
            body = super()._read_json_body()
            requests.append((self.path, body.get("wpUserId"), body.get("requestId")))
            return body

        def _json_response(self, payload, status=200):
            if self.path.startswith("/v1/responses/"):
                replies.append((self.path, status, payload.get("requestId")))
            if self.path.startswith("/v1/account/snapshot?"):
                snapshots.append(status)
            return super()._json_response(payload, status)

    with main.ThreadingHTTPServer(("127.0.0.1", 4317), Observer) as sidecar:
        backend = probe.start_backend(delivery.DeliveryBackend)
        threading.Thread(target=sidecar.serve_forever, daemon=True).start()
        try:
            home = probe.prepare_user_home(probe.DIRECT_MODEL, actor)
            for phase in ("bridge", "bridge-readback"):
                subprocess.run([*wp, "eval-file", "scripts/qualification/consumers.php", phase],
                               check=True, timeout=160)
            ids = json.loads(Path("/tmp/bridge-ids").read_text())
            paths = ["/v1/responses/text"] * 2 + ["/v1/responses/image"]
            if (len(ids) != 3 or len(set(ids)) != 3 or snapshots != [200]
                    or requests != list(zip(paths, [actor] * 3, ids))
                    or replies != list(zip(paths, [200] * 3, ids)) or any(home.glob(".wp-models-*"))):
                raise ValueError("Sidecar actor, requests, replies, SQL rows or cleanup did not match")
            evidence = dict(delivery.verify(2), actor=actor, ids=ids, cli=version,
                            sidecar_sha256=hashlib.sha256(Path(main.__file__).read_bytes()).hexdigest())
            print("BRIDGE " + json.dumps(evidence))
        finally:
            sidecar.shutdown()
            backend.shutdown()
            backend.server_close()


if __name__ == "__main__":
    run()
