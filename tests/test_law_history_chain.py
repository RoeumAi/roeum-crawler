"""법령 연혁 사슬 순수 함수(앞 붙이기): link·plan_chain·check·undo_ops."""
import unittest

from scripts.core import law_history_chain as chain


def r(_id, doc, eff, art="1", law="L", version=None, prev=None, history=True):
    meta = {"law_id": law, "effective": eff, "history": history}
    if version is not None:
        meta.update(version=version, current_version=version, previous_version_id=prev)
    return {"_id": _id, "doc_id": doc, "chunk_id": f"{doc}:{art}", "article_number": art, "metadata": meta}


def by_id(rows):
    return {x["_id"]: x["metadata"] for x in rows}


class ChainTest(unittest.TestCase):
    def test_front_attach_renumbers_stored_rows(self):
        stored = [r("s18", "d18", "2018-01-01", version=1), r("s19", "d19", "2019-01-01", version=2, prev="s18")]
        new, relink = chain.plan_chain(stored, [r("n14", "d14", "2014-01-01")])
        self.assertEqual((new[0]["metadata"]["version"], new[0]["metadata"]["previous_version_id"]), (1, None))
        self.assertEqual([x[0]["_id"] for x in relink], ["s18", "s19"])
        self.assertEqual(relink[0][1], {"version": 1, "current_version": 1, "previous_version_id": None})
        m = by_id(relink and [x[0] for x in relink])
        self.assertEqual((m["s18"]["version"], m["s18"]["previous_version_id"]), (2, "n14"))
        self.assertEqual((m["s19"]["version"], m["s19"]["previous_version_id"]), (3, "s18"))

    def test_article_only_in_old_or_new_versions_not_relinked(self):
        stored = [r("s18", "d18", "2018-01-01", art="9", version=1)]
        new, relink = chain.plan_chain(stored, [r("n14", "d14", "2014-01-01", art="3")])
        self.assertEqual(relink, [])
        self.assertEqual(new[0]["metadata"]["version"], 1)

    def test_article_gone_and_back_links_to_latest_row(self):
        stored = [r("s19", "d19", "2019-01-01", version=1)]
        cands = [r("n14", "d14", "2014-01-01"), r("o18", "d18", "2018-01-01", art="2")]
        new, relink = chain.plan_chain(stored, cands)
        m = by_id(relink and [x[0] for x in relink])
        self.assertEqual((m["s19"]["version"], m["s19"]["previous_version_id"]), (2, "n14"))

    def test_annex_slot_uses_same_rule(self):
        stored = [r("s18", "d18", "2018-01-01", art="별표1", version=1)]
        _, relink = chain.plan_chain(stored, [r("n14", "d14", "2014-01-01", art="별표1")])
        self.assertEqual(relink[0][0]["metadata"]["version"], 2)

    def test_idempotent(self):
        rows = chain.link([r("a", "d1", "2014-01-01"), r("b", "d2", "2018-01-01")])
        new, relink = chain.plan_chain(rows, rows)
        self.assertEqual((new, relink), ([], []))

    def test_other_laws_are_separate_chains(self):
        rows = chain.link([r("a", "d1", "2014-01-01", law="A"), r("b", "d2", "2018-01-01", law="B")])
        self.assertEqual([x["metadata"]["version"] for x in rows], [1, 1])

    def test_check_flags_between_insert_but_allows_append_and_same_doc_fill(self):
        stored = [r("s14", "d14", "2014-01-01", version=1), r("s18", "d18", "2018-01-01", version=2, prev="s14")]
        between = chain.link(stored + [r("n16", "d16", "2016-01-01")])
        self.assertTrue(any(v.startswith("I5") for v in chain.check(between, {"n16"})))
        front = chain.link(stored + [r("n10", "d10", "2010-01-01")])
        self.assertEqual(chain.check(front, {"n10"}), [])
        append = chain.link(stored + [r("n20", "d20", "2020-01-01")])
        self.assertEqual(chain.check(append, {"n20"}), [])
        fill = chain.link(stored + [r("n14b", "d14", "2014-01-01", art="2")])
        self.assertEqual(chain.check(fill, {"n14b"}), [])

    def test_check_flags_i1_i2_i3_i4(self):
        rows = [r("a", "d1", "2014-01-01", version=1), r("b", "d2", "2018-01-01", version=3, prev="zzz", history=False)]
        found = "\n".join(chain.check(rows))
        for code in ("I1", "I2", "I3"):
            self.assertIn(code, found)
        dup = chain.link([r("a", "d1", "2014-01-01"), r("b", "d1", "2014-01-01")])
        self.assertTrue(any(v.startswith("I4") for v in chain.check(dup)))

    def test_relink_update_has_only_chain_fields(self):
        row = chain.link([r("a", "d1", "2014-01-01")])[0]
        self.assertEqual(set(chain.relink_update(row)["$set"]),
                         {"metadata.version", "metadata.current_version", "metadata.previous_version_id"})

    def test_undo_ops_reverse_relinks(self):
        lines = [{"run_id": "x"}, {"_id": "n1"},
                 {"relink": True, "_id": "a", "before": {"version": 1, "current_version": 1, "previous_version_id": None},
                  "after": {"version": 2, "current_version": 2, "previous_version_id": "n1"}},
                 {"relink": True, "_id": "b", "before": {"version": 2, "current_version": 2, "previous_version_id": "a"},
                  "after": {"version": 3, "current_version": 3, "previous_version_id": "a"}}]
        ops = chain.undo_ops(lines)
        self.assertEqual((ops["run_id"], ops["inserted_ids"], [x["_id"] for x in ops["relinks"]]), ("x", ["n1"], ["b", "a"]))


if __name__ == "__main__":
    unittest.main()
