"""The signed-in route: a Unix socket that only nginx reaches, with one exact Host and Origin. No network."""
import contextlib
import http.client
import io
import json
import os
from pathlib import Path
import socket
import stat
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import server
import priorities
from test_server_priority import ARM, Pool

HOST = "saga.internal:8444"
ORIGIN = "https://" + HOST


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=5)
        self.path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(5)
        self.sock.connect(self.path)


def ask(client, method="GET", path="/api/dispatch", body=None, **headers):
    """(status, body). Only the headers given are sent; None leaves one out."""
    try:
        client.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        if body is not None:
            headers.setdefault("Content_Length", str(len(body)))
        for key, value in headers.items():
            for one in value if isinstance(value, list) else [value]:
                if one is not None:
                    client.putheader(key.replace("_", "-"), one)
        client.endheaders(body)
        response = client.getresponse()
        return response.status, response.read()
    finally:
        client.close()


class SocketDir(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)
        self.path = self.folder / "v.sock"
        self.local = server.Viewer(0)
        self.addCleanup(self.local.server_close)

    def open(self, path=None):
        proxy = server.SignedInViewer(str(path or self.path), ORIGIN, self.local)
        self.addCleanup(proxy.server_close)
        return proxy

    def quiet(self, path=None):
        """open_signed_in, which must not raise. (server or None, what it logged)"""
        with contextlib.redirect_stderr(io.StringIO()) as log:
            proxy = server.open_signed_in(str(path or self.path), ORIGIN, self.local)
        if proxy:
            self.addCleanup(proxy.server_close)
        return proxy, log.getvalue()


class SocketFile(SocketDir):
    def test_the_socket_is_never_open_to_everyone_whatever_the_umask(self):
        for mask in (0, 0o077):
            old = os.umask(mask)
            try:
                proxy = self.open()
            finally:
                os.umask(old)
            self.assertEqual(stat.S_IMODE(self.path.lstat().st_mode), 0o660)
            proxy.server_close()

    def test_the_socket_takes_the_group_of_a_setgid_directory(self):
        other = [g for g in os.getgroups() if g != os.getegid()]
        if not other:
            self.skipTest("this account is in one group only")
        os.chown(self.folder, -1, other[0])
        os.chmod(self.folder, 0o2750)
        self.open()
        self.assertEqual(self.path.lstat().st_gid, other[0])

    def test_a_stale_socket_is_replaced(self):
        old = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old.bind(str(self.path))
        old.close()     # the file stays, as after a kill
        before = self.path.lstat().st_ino, self.path.lstat().st_ctime_ns
        proxy, log = self.quiet()
        self.assertIsNotNone(proxy, log)
        self.assertNotEqual((self.path.lstat().st_ino, self.path.lstat().st_ctime_ns), before)

    def test_only_a_socket_of_this_account_is_replaced(self):
        target = self.folder / "target"
        target.write_text("keep")
        for make in (lambda: self.path.write_text("keep"), lambda: self.path.symlink_to(target),
                     lambda: self.path.mkdir()):
            make()
            before = self.path.lstat()
            proxy, log = self.quiet()
            self.assertIsNone(proxy)
            self.assertIn("signed-in socket not opened", log)
            self.assertEqual(self.path.lstat().st_ino, before.st_ino)
            self.path.rmdir() if self.path.is_dir() else self.path.unlink()
        old = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(old.close)
        old.bind(str(self.path))
        with patch.object(server.os, "geteuid", return_value=os.geteuid() + 1):
            proxy, log = self.quiet()
        self.assertIsNone(proxy)
        self.assertTrue(stat.S_ISSOCK(self.path.lstat().st_mode))
        self.assertEqual(target.read_text(), "keep")

    def test_a_socket_that_cannot_be_made_is_logged_and_not_raised(self):
        proxy, log = self.quiet(self.folder / "missing" / "v.sock")
        self.assertIsNone(proxy)
        self.assertIn("signed-in socket not opened", log)

    def test_a_directory_others_can_write_to_is_refused(self):
        for mode in (0o777, 0o770):
            os.chmod(self.folder, mode)
            proxy, log = self.quiet()
            self.assertIsNone(proxy)
            self.assertFalse(self.path.exists())
        os.chmod(self.folder, 0o700)


class Flags(unittest.TestCase):
    def refused(self, *argv):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()), \
                patch.object(server, "Viewer", side_effect=AssertionError("it started")):
            server.main(list(argv))

    def test_the_two_flags_go_together(self):
        self.refused("--proxy-socket", "/run/x/v.sock")
        self.refused("--proxy-origin", ORIGIN)

    def test_the_origin_is_one_https_origin_with_no_path(self):
        for bad in ("http://saga.internal:8444", "saga.internal:8444", ORIGIN + "/", ORIGIN + "/dispatch/", "https://",
                    ORIGIN + "?x", ORIGIN + "#x", "https://u@saga.internal:8444", ORIGIN + " ", ORIGIN + "\n",
                    ORIGIN + "," + ORIGIN, "https://*:8444", "https://SAGA.internal:8444", "null", ""):
            with self.subTest(bad=bad):
                self.refused("--proxy-socket", "/run/x/v.sock", "--proxy-origin", bad)
        self.refused("--proxy-socket", "/run/x/v.sock", "--proxy-origin", ORIGIN, "--proxy-origin", ORIGIN)
        self.refused("--proxy-socket", "/run/x/v.sock", "--proxy-socket", "/run/y/v.sock", "--proxy-origin", ORIGIN)

    def test_the_socket_path_is_absolute(self):
        self.refused("--proxy-socket", "v.sock", "--proxy-origin", ORIGIN)

    def run_main(self, *argv):
        """server.main with nothing really listening on 8787: what it opened."""
        opened = []
        real = server.Viewer

        class Once(real):
            def __init__(self, port=0, *args, **more):
                super().__init__(0, *args, **more)
                opened.append(self)

            def serve_forever(self, *args):
                pass
        with patch.object(server, "Viewer", Once), \
                patch.object(server, "open_signed_in", side_effect=lambda *a: opened.append(a)) as asked:
            server.main(["--port", "0", *argv])
        return opened, asked

    def test_without_the_flags_nothing_changes(self):
        opened, asked = self.run_main()
        self.assertEqual(len(opened), 1)
        asked.assert_not_called()

    def test_a_socket_that_fails_leaves_the_open_page_serving(self):
        opened, asked = self.run_main("--proxy-socket", "/run/x/v.sock", "--proxy-origin", ORIGIN)
        asked.assert_called_once_with("/run/x/v.sock", ORIGIN, opened[0])


class Requests(Pool):
    def setUp(self):
        super().setUp()
        self.soaks()
        self.local = server.Viewer(0, names=["saga.internal"])
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / "v.sock"
        self.proxy = server.SignedInViewer(str(self.path), ORIGIN, self.local)
        for one in (self.local, self.proxy):
            self.addCleanup(one.server_close)
            threading.Thread(target=one.serve_forever, args=(0.02,), daemon=True).start()
            self.addCleanup(one.shutdown)

    def signed(self, *args, **headers):
        headers.setdefault("Host", HOST)
        return ask(UnixConnection(self.path), *args, **headers)

    def plain(self, *args, **headers):
        return ask(http.client.HTTPConnection("127.0.0.1", self.local.server_port, timeout=5), *args, **headers)

    def change(self, send, **headers):
        body = json.dumps(dict(kind="primary", workload=ARM, priority=5)).encode()
        return send("POST", "/api/priority", body, **dict(dict(Content_Type="application/json"), **headers))

    def untouched(self):
        self.assertFalse((self.pool / priorities.FILE).exists())
        self.assertFalse((self.pool / priorities.LOG).exists())

    def test_the_page_its_files_and_its_data_are_served(self):
        for route in list(server.ASSETS) + ["/api/dispatch", "/api/runs"]:
            self.assertEqual(self.signed("GET", route)[0], 200, route)
            self.assertEqual(self.signed("GET", route, Origin=ORIGIN, Sec_Fetch_Site="same-origin")[0], 200, route)

    def test_the_return_from_sign_in_opens_the_page_and_no_data(self):
        back = dict(Sec_Fetch_Site="cross-site", Sec_Fetch_Mode="navigate", Sec_Fetch_Dest="document")
        self.assertEqual(self.signed("GET", "/", **back)[0], 200)
        self.assertEqual(self.signed("GET", "/api/dispatch", **back)[0], 403)

    def test_a_read_with_any_other_host_or_origin_is_refused(self):
        port = self.local.server_port
        for headers in (dict(Host=None), dict(Host="saga.internal"), dict(Host="saga.internal:%d" % port),
                        dict(Host="127.0.0.1:%d" % port), dict(Host="localhost:8444"), dict(Host="localhost"),
                        dict(Host=[HOST, HOST]), dict(Host="saga.internal:8443"), dict(Origin="http://" + HOST),
                        dict(Origin="null"), dict(Origin="https://saga.internal"), dict(Origin=[ORIGIN, ORIGIN]),
                        dict(Sec_Fetch_Site="cross-site"), dict(Sec_Fetch_Site="same-site")):
            for route in ("/", "/app.js", "/api/status"):
                self.assertEqual(self.signed("GET", route, **headers)[0], 403, (route, headers))

    def test_a_priority_change_is_saved(self):
        status, reply = self.change(self.signed, Origin=ORIGIN, Sec_Fetch_Site="same-origin")
        self.assertEqual((status, json.loads(reply)["priority"]), (200, 5))
        self.assertEqual(priorities.table(self.pool), {ARM: 5})

    def test_a_priority_change_needs_the_exact_host_and_origin(self):
        port = self.local.server_port
        for headers in (dict(), dict(Origin="http://" + HOST), dict(Origin="null"), dict(Origin="https://evil.example"),
                        dict(Origin=ORIGIN + "/"), dict(Origin="https://saga.internal"), dict(Origin=[ORIGIN, ORIGIN]),
                        dict(Origin="http://127.0.0.1:%d" % port, Host="127.0.0.1:%d" % port),
                        dict(Origin="http://saga.internal:%d" % port, Host="saga.internal:%d" % port),
                        dict(Origin=ORIGIN, Host=None), dict(Origin=ORIGIN, Host="saga.internal"),
                        dict(Origin=ORIGIN, Sec_Fetch_Site="same-site")):
            self.assertEqual(self.change(self.signed, **headers)[0], 403, headers)
        self.untouched()

    def test_the_open_page_never_takes_the_signed_in_host_or_origin(self):
        host = "saga.internal:%d" % self.local.server_port
        for headers in (dict(Host=HOST, Origin=ORIGIN), dict(Host=HOST, Origin="http://" + HOST),
                        dict(Host=host, Origin=ORIGIN), dict(Host=host, Origin="https://" + host)):
            self.assertEqual(self.change(self.plain, **headers)[0], 403, headers)
            self.assertEqual(self.plain("GET", "/api/dispatch", **headers)[0], 403, headers)
        self.assertEqual(self.plain("GET", "/api/dispatch", Host=HOST)[0], 403)
        self.untouched()
        self.assertEqual(self.change(self.plain, Host=host, Origin="http://" + host)[0], 200)

    def test_both_pages_share_one_set_of_answers(self):
        for name in server.Viewer.CACHES:
            self.assertIs(getattr(self.proxy, name), getattr(self.local, name))


if __name__ == "__main__":
    unittest.main()
