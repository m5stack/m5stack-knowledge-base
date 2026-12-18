"""Run a disposable HTTP service and exercise an actual browser session and revocation."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx


def main():
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
        env = dict(os.environ, KB_HOME=tmp)
        cli = [sys.executable, "-m", "kb.cli"]
        token = subprocess.check_output(cli + ["init"], text=True, env=env).strip()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        p = subprocess.Popen(cli + ["serve", "--port", str(port)], env=env)
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}/api/v1/", trust_env=False) as client:
                for _ in range(100):
                    try:
                        assert client.get("/me").status_code == 401
                        break
                    except httpx.ConnectError:
                        time.sleep(0.05)
                admin = {"Authorization": "Bearer " + token}
                user = (
                    client.post(
                        "/admin/keys",
                        headers=admin,
                        json={
                            "name": "smoke",
                            "scopes": ["files.read"],
                            "files_collections": ["schematics"],
                        },
                    )
                    .raise_for_status()
                    .json()
                )
                login = client.post(
                    "/session", headers={"X-KB-Request": "web"}, json={"token": user["token"]}
                )
                assert login.json()["files_collections"] == ["schematics"]
                limited = client.get("/admin/status")
                revoked = client.post("/admin/keys/" + user["id"] + "/revoke", headers=admin)
                after = client.get("/me")
                audit = client.get("/admin/audit", headers=admin)
                codes = [x.status_code for x in (login, limited, revoked, after, audit)]
                assert codes == [200, 403, 200, 401, 200], codes
                assert user["token"] not in audit.text and token not in audit.text
                assert any(x["result"] == 403 for x in audit.json()["results"])
                assert token.encode() not in (Path(tmp) / "manifest.sqlite").read_bytes()
                print(
                    json.dumps(
                        {
                            "actions": ["login", "denied_admin", "revoke", "old_session", "audit"],
                            "http": codes,
                            "audit_records": len(audit.json()["results"]),
                        }
                    )
                )
        finally:
            p.terminate()
            p.wait(timeout=10)


if __name__ == "__main__":
    main()
