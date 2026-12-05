"""The hub's operating side (0.29): the audit file, bursts, revoking with tombstones and registering again, offline,
clock skew. Everything runs on HubCore over temp files with a clock moved by hand."""
import hashlib
import os
import stat
import tempfile
import threading
import time
import unittest
from datetime import timedelta
from pathlib import Path

from sampan import hubproto as hp
from sampan.hub.auditlog import MAX_BYTES, AuditFile, clean
from sampan.hub.core import AUTH_FAILED_WINDOW, HubCore
from tests.hub_helpers import hello_payload, hub_with_machines, message, principal

L, D = principal("laptop"), principal("desktop")
SECRET = "sk-Zq9" + "X" * 30


def code_of(fn):
    try:
        fn()
    except hp.ProtoError as e:
        return e.code
    return None


def audit_lines(path):
    return [ln.split("\t") for ln in (Path(path).parent / "audit.log").read_text().splitlines()]


class AuditFileTest(unittest.TestCase):
    def test_every_audit_row_is_also_a_line_in_a_private_file(self):
        hub, _, path = hub_with_machines()
        lines = audit_lines(path)
        actions = [a["action"] for a in reversed(hub.audit_log())]
        self.assertEqual([ln[2] for ln in lines], actions)
        self.assertEqual(stat.S_IMODE(os.stat(Path(path).parent / "audit.log").st_mode), 0o600)
        self.assertTrue(all(len(ln) == 5 for ln in lines))

    def test_clean_masks_credentials_drops_control_characters_and_cuts_the_length(self):
        out = clean(f"a\nb\tc\x1b[31m TOKEN={SECRET} x")
        self.assertNotIn(SECRET, out)
        self.assertFalse(any(c in out for c in "\n\t\x1b"))
        self.assertLessEqual(len(clean("y" * 500)), 200)

    def test_a_reason_is_cleaned_in_the_table_and_in_the_file(self):
        hub, _, path = hub_with_machines()
        hub.revoke("laptop", reason=f"lost\nin a taxi API_KEY={SECRET}" + "z" * 400)
        for detail in (hub.audit_log()[0]["detail"], audit_lines(path)[-1][4]):
            self.assertNotIn(SECRET, detail)
            self.assertNotIn("\n", detail)
            self.assertLessEqual(len(detail), 200)

    def test_the_file_rotates_by_size_and_a_file_that_cannot_be_written_never_fails_a_request(self):
        hub, _, path = hub_with_machines()
        f = Path(path).parent / "audit.log"
        f.write_text("x" * MAX_BYTES)
        hub.audit("admin", "probe")
        hub.db.commit()
        self.assertTrue((Path(path).parent / "audit.log.1").exists())
        self.assertLess(f.stat().st_size, 1000)
        hub.audit_file.path = str(Path(path).parent / "nodir" / "audit.log")
        hub.audit("admin", "probe2")  # no directory: the table row is written, nothing raises
        hub.db.commit()
        self.assertTrue(hub.audit_file.failed)
        self.assertEqual(hub.audit_log()[0]["action"], "probe2")


class BurstTest(unittest.TestCase):
    def test_auth_failed_gets_one_line_per_window_and_a_count_after(self):
        hub, _, path = hub_with_machines()
        for _ in range(50):
            hub.note_auth_failed()
        self.assertEqual([a["action"] for a in hub.audit_log()].count("auth-failed"), 1)
        hub._auth_start -= AUTH_FAILED_WINDOW + 1  # the window is over
        hub.tick()
        actions = [a["action"] for a in hub.audit_log()]
        self.assertIn("auth-failed-count", actions)
        self.assertIn("49 more", hub.audit_log()[0]["detail"])
        self.assertEqual(audit_lines(path)[-1][2], "auth-failed-count")

    def test_a_poll_that_replaces_another_is_audited_once_per_window(self):
        hub, _, _ = hub_with_machines()
        results = []

        def poll():
            try:
                results.append(hub.poll(L, wait=3))
            except hp.ProtoError as e:
                results.append(e.code)
        t1 = threading.Thread(target=poll)
        t1.start()
        time.sleep(0.2)
        t2 = threading.Thread(target=poll)
        t2.start()
        t1.join(3)
        self.assertEqual(results[0], "superseded")
        t2.join(5)
        self.assertEqual([a["action"] for a in hub.audit_log()].count("poll-superseded"), 1)
        self.assertEqual(hub.audit_log()[0]["subject"], "self/laptop")


class HelloAuditTest(unittest.TestCase):
    def test_a_too_old_client_and_a_name_taken_are_audited(self):
        hub, _, _ = hub_with_machines()
        hub.set_meta("min_client_proto", 2)
        self.assertEqual(code_of(lambda: hub.hello(L, hello_payload("laptop"))), "upgrade-required")
        hub.set_meta("min_client_proto", 1)
        self.assertEqual(code_of(lambda: hub.hello(principal("other"), hello_payload("laptop") | {"machine_id": "id-x"})), "name-taken")
        actions = [a["action"] for a in hub.audit_log()]
        self.assertIn("hello-refused", actions)
        self.assertIn("name-taken", actions)

    def test_the_clock_skew_each_machine_reports_is_kept(self):
        hub, clock, _ = hub_with_machines()
        hub.hello(L, hello_payload("laptop") | {"client_time": hp.iso(clock() + timedelta(minutes=7))})
        hub.hello(D, hello_payload("desktop") | {"client_time": "not a time"})
        self.assertEqual(hub.skews(), {("self", "laptop"): 420})


class TombstoneCannotBeTakenTest(unittest.TestCase):
    def test_nobody_can_register_a_name_or_machine_id_that_is_a_tombstone(self):
        hub, _, _ = hub_with_machines()
        hub.revoke("laptop")
        tomb = hub.machines()[0]["tombstone"] if "tombstone" in hub.machines()[0] else None
        mine = principal("mallory")
        self.assertEqual(code_of(lambda: hub.hello(mine, hello_payload(tomb))), "bad-request")
        self.assertEqual(code_of(lambda: hub.hello(mine, {**hello_payload("x"), "machine_id": "id-laptop~revoked~abc"})), "bad-request")
        self.assertEqual(code_of(lambda: hub.hello(mine, {**hello_payload("x"), "machine_id": "i" * 65})), "bad-request")

    def test_a_tombstone_that_would_collide_gets_a_random_suffix_and_revoke_still_commits(self):
        hub, _, _ = hub_with_machines()
        tag = "~revoked~" + hashlib.sha256(b"client-laptop").hexdigest()[:10]
        hub.db.execute("INSERT INTO machines(client_id,machine_id,name,state) VALUES('c-x','id-x','laptop" + tag + "','pending')")
        hub.db.commit()  # a row that already holds the name the tombstone would take (written behind the validation)
        hub.revoke("laptop")
        raw = hub.db.execute("SELECT name FROM machines WHERE client_id='client-laptop'").fetchone()[0]
        self.assertTrue(raw.startswith("laptop~revoked~"))
        self.assertNotEqual(raw, "laptop" + tag)


class RefusedHelloIsNotAFloodTest(unittest.TestCase):
    def test_a_client_that_keeps_asking_with_a_taken_name_or_an_old_version_gets_one_line_per_window(self):
        hub, _, _ = hub_with_machines()
        hub.set_meta("min_client_proto", 2)
        for _ in range(40):
            code_of(lambda: hub.hello(L, hello_payload("laptop")))
        hub.set_meta("min_client_proto", 1)
        mallory = principal("mallory")
        for _ in range(40):
            code_of(lambda: hub.hello(mallory, hello_payload("laptop") | {"machine_id": "id-m"}))
        actions = [a["action"] for a in hub.audit_log()]
        self.assertEqual(actions.count("hello-refused"), 1)
        self.assertEqual(actions.count("name-taken"), 1)


class RevokeTest(unittest.TestCase):
    def test_revoke_tombstones_the_names_and_keeps_what_they_were(self):
        hub, _, _ = hub_with_machines()
        hub.revoke("laptop", reason="lost")
        rows = {m["client_id"]: m for m in hub.machines()}
        m = rows["client-laptop"]
        self.assertEqual((m["state"], m["name"]), ("revoked", "laptop"))  # shown by the name it had
        tag = "~revoked~" + hashlib.sha256(b"client-laptop").hexdigest()[:10]
        self.assertEqual(m["tombstone"], "laptop" + tag)
        raw = hub.db.execute("SELECT name, machine_id, note FROM machines WHERE client_id='client-laptop'").fetchone()
        self.assertEqual((raw["name"], raw["machine_id"]), ("laptop" + tag, "id-laptop" + tag))
        self.assertIn("lost", raw["note"])

    def test_revoking_again_changes_nothing_and_writes_no_second_line(self):
        hub, _, _ = hub_with_machines()
        hub.revoke("laptop")
        n = len(hub.audit_log())
        self.assertTrue(hub.revoke("laptop")["already"])
        self.assertEqual(len(hub.audit_log()), n)
        self.assertEqual(code_of(lambda: hub.approve("laptop")), "revoked")

    def test_an_older_revoke_that_left_the_names_alone_gets_its_tombstones_now(self):
        hub, _, _ = hub_with_machines()
        hub.db.execute("UPDATE machines SET state='revoked' WHERE client_id='client-laptop'")
        hub.db.commit()
        self.assertTrue(hub.revoke("laptop")["already"])
        self.assertIn("machine-tombstoned", [a["action"] for a in hub.audit_log()])
        self.assertTrue(hub.db.execute("SELECT name FROM machines WHERE client_id='client-laptop'").fetchone()[0].startswith("laptop~revoked~"))

    def test_the_revoked_client_still_hears_revoked_not_a_mismatch(self):
        hub, _, _ = hub_with_machines()
        hub.revoke("laptop")
        self.assertEqual(code_of(lambda: hub.hello(L, hello_payload("laptop"))), "revoked")
        for call in (lambda: hub.fetch(L), lambda: hub.peers(L), lambda: hub.ack(L, [], "taken")):
            self.assertEqual(code_of(call), "revoked")

    def test_the_same_machine_registers_again_under_a_new_client(self):
        hub, clock, _ = hub_with_machines()
        hub.send(L, message(clock, to="desktop", sender="laptop"))
        hub.revoke("laptop", reason="stolen")
        new = principal("laptop2")
        r = hub.hello(new, hello_payload("laptop"))  # same machine id, same name, a new client
        self.assertEqual(r["state"], "pending")
        self.assertNotEqual(r["code"], hp_code("id-laptop", "client-laptop"))
        self.assertEqual(hub.approve("laptop", code=r["code"])["state"], "active")
        self.assertIn("machine-reregistered", [a["action"] for a in hub.audit_log()])
        self.assertEqual(hub.hello(new, hello_payload("laptop"))["state"], "active")
        self.assertEqual(code_of(lambda: hub.fetch(L)), "revoked")  # the old client is still refused
        self.assertEqual(hub.fetch(new), [])  # and what was rejected before is not handed to the new registration

    def test_revoking_the_new_registration_does_not_touch_the_old_tombstone(self):
        hub, _, _ = hub_with_machines()
        hub.revoke("laptop")
        hub.hello(principal("laptop2"), hello_payload("laptop"))
        hub.revoke("laptop")  # the live name is the new one
        self.assertEqual(sorted(m["state"] for m in hub.machines() if m["name"] == "laptop"), ["revoked", "revoked"])
        self.assertEqual(len({m["tombstone"] for m in hub.machines() if "tombstone" in m}), 2)

    def test_a_second_hub_core_on_the_same_file_ends_a_waiting_poll_within_a_second(self):
        hub, clock, path = hub_with_machines()
        results, started = [], threading.Event()

        def poll():
            started.set()
            t0 = time.monotonic()
            try:
                hub.poll(L, wait=20)
                results.append(("returned", time.monotonic() - t0))
            except hp.ProtoError as e:
                results.append((e.code, time.monotonic() - t0))
        t = threading.Thread(target=poll)
        t.start()
        started.wait(2)
        time.sleep(0.3)
        admin = HubCore(path, clock=clock)  # what `sampan hub revoke` opens: a different object, the same file
        admin.revoke("laptop")
        admin.close()
        t.join(5)
        self.assertEqual(results[0][0], "revoked")
        self.assertLess(results[0][1], 1.5)  # the poll looks again every half second; the token's lifetime is not involved
        self.assertEqual(code_of(lambda: hub.send(L, message(clock))), "revoked")


class OfflineTest(unittest.TestCase):
    def test_a_machine_that_has_not_asked_for_two_minutes_looks_offline(self):
        hub, clock, _ = hub_with_machines()
        clock.advance(seconds=119)
        self.assertTrue(hub.peers(D)[0]["online"])
        clock.advance(seconds=2)
        peers = hub.peers(D)  # D asking does not refresh the laptop's last_seen
        self.assertFalse(peers[0]["online"])
        self.assertFalse(next(m for m in hub.machines() if m["name"] == "laptop")["online"])


def hp_code(machine_id, client_id):
    from sampan.hub.core import verification_code
    return verification_code(machine_id, client_id)


if __name__ == "__main__":
    unittest.main()


class ClientsFileTest(unittest.TestCase):
    def setUp(self):
        from sampan.hub.clients import ClientsFile
        self.ClientsFile = ClientsFile
        self.dir = Path(tempfile.mkdtemp())
        self.path = self.dir / "clients"
        self.path.write_text("# machines\nclient-laptop\n\n  client-desktop  \n")
        os.chmod(self.path, 0o600)
        self.now = [0.0]

    def make(self, **kw):
        return self.ClientsFile(self.path, clock=lambda: self.now[0], **kw)

    def test_reads_ids_skipping_blank_and_comment_lines(self):
        c = self.make()
        self.assertTrue("client-laptop" in c and "client-desktop" in c)
        self.assertFalse("# machines" in c or "" in c or "client-x" in c)
        self.assertEqual(len(c), 2)

    def test_a_new_line_is_taken_up_without_a_restart_and_a_removed_one_is_dropped(self):
        c = self.make()
        self.path.write_text("client-laptop\nclient-laptop2\n")
        self.now[0] += 2
        self.assertTrue("client-laptop2" in c)
        self.assertFalse("client-desktop" in c)

    def test_the_file_is_not_read_again_within_a_second(self):
        c = self.make()
        self.path.write_text("client-other\n")
        self.now[0] += 0.2
        self.assertFalse("client-other" in c)

    def test_an_unreadable_or_loosened_file_keeps_the_last_good_list(self):
        c = self.make()
        os.chmod(self.path, 0o644)
        self.now[0] += 2
        self.assertTrue("client-laptop" in c)  # never opens up, never forgets
        os.chmod(self.path, 0o600)
        self.path.unlink()
        self.now[0] += 2
        self.assertTrue("client-laptop" in c)

    def test_the_command_line_ids_are_added_and_a_bad_file_refuses_to_start(self):
        c = self.make(extra={"client-cli"})
        self.assertTrue("client-cli" in c)
        os.chmod(self.path, 0o666)
        with self.assertRaises(ValueError):
            self.make()
        with self.assertRaises(ValueError):
            self.ClientsFile(self.dir / "nope")


class ReviewFixesTest(unittest.TestCase):
    def test_a_machine_registered_with_a_tilde_before_the_rule_keeps_working_but_nobody_new_gets_one(self):
        hub, _, _ = hub_with_machines()
        hub.db.execute("UPDATE machines SET name='old~name' WHERE client_id='client-laptop'")
        hub.db.commit()
        self.assertEqual(hub.hello(L, hello_payload("laptop") | {"name": "old~name"})["state"], "active")
        self.assertEqual(code_of(lambda: hub.hello(principal("new"), hello_payload("new") | {"name": "new~name"})), "bad-request")

    def test_machine_rename_refuses_what_the_hub_would_refuse(self):
        from sampan import machine
        for bad in ("a~b", "a/b", "x" * 65):
            self.assertIsInstance(machine.rename(Path(tempfile.mkdtemp()) / "config.toml", bad), str)

    def test_parse_time_survives_a_value_that_overflows_utc(self):
        self.assertIsNone(hp.parse_time("0001-01-01T00:00:00+01:00"))
        hub, _, _ = hub_with_machines()
        hub.hello(L, hello_payload("laptop") | {"client_time": "0001-01-01T00:00:00+01:00"})  # no 500

    def test_the_audit_file_rotates_once_when_two_processes_try(self):
        hub, _, path = hub_with_machines()
        f = Path(path).parent / "audit.log"
        f.write_text("x" * MAX_BYTES)
        other = AuditFile(f)
        hub.audit_file.append("t", "a", "b", "c", "d")
        other.append("t", "a", "b", "c", "d")  # the file is small now: no second rotation, the old copy is not overwritten
        self.assertTrue((Path(path).parent / "audit.log.1").stat().st_size >= MAX_BYTES)


class ClientsFileOwnerTest(unittest.TestCase):
    def test_a_list_in_a_folder_others_can_write_is_refused(self):
        from sampan.hub.clients import ClientsFile
        d = Path(tempfile.mkdtemp())
        path = d / "clients"
        path.write_text("client-a\n")
        os.chmod(path, 0o600)
        os.chmod(d, 0o777)
        self.addCleanup(os.chmod, d, 0o700)
        with self.assertRaises(ValueError):
            ClientsFile(path)
        os.chmod(d, 0o755)
        self.assertEqual(len(ClientsFile(path)), 1)
