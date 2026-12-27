"""Synthetic account states only."""
import unittest
from psm.phd_routing import eligibility, partition, owners


def snapshot():
    return {"xhs_instances":{k:{"circuit":None} for k in "AB"},
            "xhs_budget":{"task_by_instance":{"phd_admissions":{k:{"remaining":3} for k in "AB"}}}}


class Routing(unittest.TestCase):
    def test_old_verify_and_partial_remain_bound_after_switch(self):
        s={"journal":[dict(person="x",instance="B",op="search",status="verification"),
                      dict(person="y",instance="B",op="detail",status="partial"),
                      dict(person="x",instance="A",op="search",status="success"),
                      dict(person="z",instance="A",op="find",status="success")]}
        self.assertEqual(owners(s),{"x":"B","y":"B"})
        st=snapshot()
        gate={"active":True,"reason":"verification","retry_at":"2026-12-26T20:00:00+08:00"}
        st["xhs_instances"]["B"]["circuit"]=gate
        routes,held,retry=partition(s,"xyz",st)
        self.assertEqual(routes,{"z":"A"})
        self.assertEqual(retry,gate["retry_at"])
        self.assertEqual(set(held),{"B"})
        gate["active"]=False
        self.assertEqual(partition(s,"xyzw",st)[0],{"x":"B","y":"B","z":"A","w":"B"})

    def test_local_manual_and_shared_stops(self):
        for side in "AB":
            st=snapshot()
            gate={"active":True,"reason":"login","manual":True}
            st["xhs_instances"][side]["circuit"]=gate
            self.assertEqual(partition({"account_assignments":{"x":side}},"xy",st)[0],{"y":"B" if side=="A" else "A"})
            for reason in ("restricted","quota"):
                gate["reason"]=reason
                routes,holds,retry=partition({},"xyz",st)
                self.assertEqual(routes,{})
                self.assertIsNone(retry)
                self.assertEqual(set(holds),set("AB"))

    def test_both_cooling_no_early_reassignment(self):
        st=snapshot()
        for side,minutes in zip("AB",(30,15)):
            st["xhs_instances"][side]["circuit"]={"active":True,"reason":"verification",
                "retry_at":f"2026-12-26T21:{minutes}:00+08:00"}
        self.assertEqual(partition({},"xyz",st)[2],"2026-12-26T21:15:00+08:00")
        self.assertEqual(partition({"account_assignments":{"x":"A"}},"x",st)[2],"2026-12-26T21:30:00+08:00")
        self.assertEqual(partition({},"xy",st)[0],{})

    def test_budget_and_bad_config(self):
        st=snapshot()
        b=st["xhs_budget"]
        b["task_by_instance"]["phd_admissions"]["A"]={"remaining":0,"retry_at":"2026-12-26T21:15:00+08:00"}
        self.assertEqual(partition({},"xy",st)[0],{"x":"B","y":"B"})
        b["task_by_instance"]["phd_admissions"]["B"]={"remaining":0,"limited_by":["task"]}
        self.assertEqual(partition({},"xyz",st)[0],{})
        b["config_error"]=True
        self.assertEqual(eligibility(st)["B"][0],"invalid_config")
