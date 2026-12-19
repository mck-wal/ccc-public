import unittest
from ccc.guard import verify

class Scope(unittest.TestCase):
    def setUp(self):
        self.expected=dict(type="managed",network="restricted",file_system=dict(type="restricted",entries=[
            dict(access="read",path=dict(type="special",value=dict(kind="root"))),
            dict(access="write",path=dict(type="path",path=r"\\?\C:\Work")),
            dict(access="write",path=dict(type="path",path=r"D:\Data")),
            dict(access="write",path=dict(type="special",value=dict(kind="tmpdir")))]))
        self.sandbox=dict(type="workspaceWrite",networkAccess=False,writableRoots=["D:/Data"],
                          excludeSlashTmp=True,excludeTmpdirEnvVar=False)
    def check(self,**overrides):
        return verify(self.expected,"never",dict(cwd="C:/Work",approvalPolicy="never",
                    sandbox={**self.sandbox,**overrides}))
    def test_workdir_implicit(self):
        self.assertTrue(self.check())
        self.assertTrue(self.check(writableRoots=["c:/WORK","D:/Data"]))
    def test_changed_write_locations(self):
        for roots in ([],None,["D:/Data","E:/Other"],["D:/Data/sub"]):
            with self.assertRaises(PermissionError):
                self.check(writableRoots=roots)
    def test_changed_temporary_scope(self):
        with self.assertRaises(PermissionError):
            self.check(excludeSlashTmp=False)
        with self.assertRaises(PermissionError):
            self.check(excludeTmpdirEnvVar=True)
