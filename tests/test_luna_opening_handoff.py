"""Opening-only LUNA handoff and exact before-send lock tests; never touches production pipe."""
from pathlib import Path
from contextlib import closing
from unittest.mock import patch
import ctypes as ct
import os
import struct
import subprocess
import time
import uuid
import unittest

from ccc import luna_presence as lp
from ccc.overview import opening_wait_caption
from tests import test_opening_handoff as handoff
from tests import test_engine as base


class Presence(unittest.TestCase):
    def test_identity_not_name(self):
        image=bytearray(256)
        image[:2]=b"MZ";struct.pack_into("<I",image,60,128);image[128:132]=b"PE\0\0"
        self.assertFalse(lp.application_image(image))
        for marker in lp.MARKERS:image.extend(marker)
        self.assertTrue(lp.application_image(image))
        self.assertEqual(lp.classify("absent",[r"E:\relocated\LunaStudio.exe"], lambda p:True),"unknown")
        self.assertEqual(lp.classify("absent",[r"E:\unrelated\LunaStudio.exe"],lambda p:False),"absent")
        self.assertEqual(lp.classify("absent",[None]),"unknown")
        self.assertEqual(lp.classify("unknown",[]),"unknown")
        self.assertEqual(lp.classify("running",[]),"running")

    def test_debounce_after_uncertainty(self):
        clock=[0];state=["absent"];guard=lp.Gate(lambda:state[0],lambda:clock[0])
        self.assertEqual(guard.sample(),"waiting")
        clock[0]=8;self.assertEqual(guard.sample(),"waiting")
        clock[0]=10;self.assertEqual(guard.sample(),"clear")
        state[0]="running";self.assertEqual(guard.sample(),"running")
        state[0]="absent";clock[0]=11;self.assertEqual(guard.sample(),"waiting")
        state[0]="unknown";clock[0]=21;self.assertEqual(guard.sample(),"unknown")
        state[0]="absent";clock[0]=22;self.assertEqual(guard.sample(),"waiting")
        clock[0]=33;self.assertEqual(guard.sample(),"clear")
        guard.reader=lambda: (_ for _ in ()).throw(OSError())
        self.assertEqual(guard.sample(),"unknown")

    @unittest.skipUnless(os.name=="nt","Windows-only pipe")
    def test_pipe_exclusion_and_release(self):
        name=r"\\.\pipe\CCC-Luna-Test-"+uuid.uuid4().hex
        lease=lp.reserve_pipe(name)
        self.assertIsNotNone(lease)
        try:self.assertIsNone(lp.reserve_pipe(name))
        finally:lease.close()
        again=lp.reserve_pipe(name)
        self.assertIsNotNone(again);again.close()

    @unittest.skipUnless(os.name=="nt","Windows-only cross-process lock")
    def test_existing_node_binding_interoperability(self):
        node=Path(os.environ.get("ProgramFiles",r"C:\Program Files"))/"nodejs"/"node.exe"
        if not node.is_file():self.skipTest("Node runtime unavailable")
        name=r"\\.\pipe\CCC-Luna-Node-Test-"+uuid.uuid4().hex
        script="const n=require('net');const s=n.createServer(c=>c.destroy());"+(
            "s.on('error',()=>{console.log('BUSY');process.exit(3)});"+
            "s.listen(process.argv[1],()=>{console.log('WON');s.close()})")
        lease=lp.reserve_pipe(name)
        self.assertIsNotNone(lease)
        try:
            result=subprocess.run([str(node),"-e",script,name],capture_output=True,text=True,timeout=8,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
            self.assertEqual((result.returncode,result.stdout.strip()),(3,"BUSY"))
        finally:lease.close()
        # Node takes the same random lock; CCC must defer, then succeed after release.
        server="const s=require('net').createServer(c=>c.destroy());s.listen(process.argv[1],()=>{console.log('WON');process.stdin.once('data',()=>{process.stdin.pause();s.close(()=>process.exit(0))})})"
        with subprocess.Popen([str(node),"-e",server,name],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,
                              creationflags=subprocess.CREATE_NO_WINDOW) as p:
            try:
                self.assertEqual(p.stdout.readline().strip(),"WON")
                self.assertIsNone(lp.reserve_pipe(name))
                p.stdin.write("exit\n");p.stdin.flush()
                self.assertEqual(p.wait(timeout=8),0)
            finally:
                if p.poll() is None:p.kill()
        again=lp.reserve_pipe(name);self.assertIsNotNone(again);again.close()


class Lease:
    def __init__(self):self.closed=0
    def close(self):self.closed+=1


class EngineHandoff(unittest.TestCase):
    setUp=handoff.OpeningHandoff.setUp
    restart=handoff.OpeningHandoff.restart
    tick=handoff.OpeningHandoff.tick
    advance=handoff.OpeningHandoff.advance
    def setup_guard(self,state):
        self.state=[state]
        self.e._luna_gate=lp.Gate(lambda:self.state[0],lambda:self.r.clock)
        self.leases=[]
        def reserve():
            lease=Lease();self.leases.append(lease);return lease
        self.e._luna_pipe=reserve
    def stable_absent(self):
        self.state[0]="absent"
        self.e._check_luna(force=True);self.advance(11);self.e._check_luna(force=True)
    def test_running_blocks_before_trigger_and_resumes_after_stable_exit(self):
        self.setup_guard("running")
        self.tick();self.advance(61);self.tick()
        self.assertEqual(self.r.sends,0);self.assertEqual(self.leases,[])
        self.assertEqual(self.db.diagnostics["luna_opening"],"running")
        self.stable_absent();self.tick()
        self.assertEqual(self.r.sends,1);self.assertEqual(len(self.leases),1)
        self.tick();self.assertEqual(self.r.sends,1)
        self.e.stop.set();self.e.release();self.assertEqual(self.leases[0].closed,1)

    def test_start_during_preflight_never_sends_or_reserves(self):
        self.setup_guard("absent")
        self.stable_absent()
        old=self.r.trigger
        def trigger(rpc,before_send=None):
            self.state[0]="running"
            return old(rpc,before_send)
        self.r.trigger=trigger
        self.tick()
        self.assertEqual(self.r.sends,0);self.assertEqual(self.db.openings(),[])
        self.assertEqual(self.leases,[])

    def test_luna_begins_while_pipe_claimed(self):
        self.setup_guard("absent");self.stable_absent()
        def race():
            self.state[0]="running";lease=Lease();self.leases.append(lease);return lease
        self.e._luna_pipe=race
        self.tick()
        self.assertEqual(self.r.sends,0);self.assertEqual(self.db.openings(),[])
        self.assertEqual(self.leases[0].closed,1)

    def test_pipe_busy_causes_no_reservation(self):
        self.setup_guard("absent");self.stable_absent()
        self.e._luna_pipe=lambda:None
        self.tick()
        self.assertEqual(self.r.sends,0);self.assertEqual(self.db.openings(),[])
        self.assertEqual(self.db.diagnostics["opening_phase"],"luna")

    def test_inflight_receipt_survives_luna_start(self):
        self.setup_guard("absent");self.stable_absent()
        self.r.next_event=lambda timeout:None
        self.tick()
        self.assertEqual(self.r.sends,1)
        self.assertIsNotNone(self.e._opening_work)
        self.state[0]="running";self.advance(61);self.tick()
        self.assertEqual(self.r.sends,1);self.assertEqual(self.leases[0].closed,0)
        self.r.next_event=lambda timeout:{"method":"turn/completed","params":{"threadId":"opening-thread","turn":{"id":"opening-1","status":"completed"}}}
        self.e._poll_opening()
        self.assertEqual(self.db.openings()[0]["turn_status"],"completed")
        self.assertEqual(self.r.sends,1)
        self.e.stop.set();self.e.release();self.assertEqual(self.leases[0].closed,1)

    def test_preflight_error_releases_pipe_and_uncertain_remains_fenced(self):
        self.setup_guard("absent");self.stable_absent()
        self.r.transport="after"
        self.tick()
        self.assertEqual(self.r.sends,1);self.assertEqual(self.leases[0].closed,0)
        self.assertTrue(self.db.get("last_anchor")["uncertain"])
        self.state[0]="running";self.advance(61);self.tick()
        self.assertEqual(self.r.sends,1)
        self.e.stop.set();self.e.release();self.assertEqual(self.leases[0].closed,1)

    def test_display_only_luna_block(self):
        self.setup_guard("running");self.tick()
        caption=opening_wait_caption(self.e.snap,self.db.get("last_anchor"),enabled=True,paused=False,
                                    now=self.r.clock,diagnostics=self.db.diagnostics)
        self.assertIn("LUNA",caption);self.assertTrue(self.db.get("timer"));self.assertTrue(self.db.get("queue"))


class OtherLanes(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    add=base.Tests.add
    def test_jobs_still_run_with_luna_active(self):
        self.e._luna_gate=lp.Gate(lambda:"running",lambda:self.clock)
        self.e._luna_pipe=lambda:self.fail("job lane must not acquire opening mutex")
        self.add();self.add("original")
        self.e.step()
        self.assertEqual(self.r.sent,[("original",base.DEFAULT),("new","do")])
        self.assertEqual(self.r.anchors,0)
        self.assertEqual(self.db.diagnostics["luna_opening"],"running")
