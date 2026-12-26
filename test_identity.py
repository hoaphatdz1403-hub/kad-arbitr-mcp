"""Offline debtor identity checks. Only synthetic court-like snippets are used."""

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from kad_identity import annotate_identity
from kad_types import KadError


class IdentityTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)
        self.texts = self.out / "Тексты"
        self.texts.mkdir(mode=0o700)
        self.docs = []

    def add(self, text):
        n = len(self.docs) + 1
        rel = f"Тексты/{n:04d}.txt"
        data = ("--- Страница 1 из 1 ---\n" + text).encode()
        (self.out / rel).write_bytes(data)
        self.docs.append(dict(index=n, txt=rel, txt_sha256=sha256(data).hexdigest(), read_complete=True))

    def test_wrong_template_and_partly_wrong_reasoning(self):
        self.add("ООО «Лиловый остров» признано несостоятельным (банкротом).")
        self.add('В отношении ООО "ЛИЛОВЫЙ ОСТРОВ" введено наблюдение.')
        self.add("В деле о банкротстве ООО «Лиловый\nостров» признать ООО «Иное» кредитором.")
        self.add("АО «Партнёр» требует взыскать с ООО «Лиловый остров» долг.")
        self.add(
            "Дело № А00-124/25. ООО «Иная компания» признано несостоятельным (банкротом). "
            "Продлить срок конкурсного производства в отношении ООО «Иная компания». " * 20
        )
        self.add(
            "Рассмотрев требование АО «Партнёр» к ООО «Лиловый остров». "
            "В отношении ООО «Другой должник» введено наблюдение. "
            "Назначить заседание по требованию к ООО «Лиловый остров»."
        )
        self.add("Отложить судебное заседание.")
        info = annotate_identity(self.out, self.docs)
        self.assertEqual(info["debtor"], "ООО «Лиловый остров»")
        self.assertEqual(info["review_indices"], [5, 6])
        self.assertEqual(info["excluded_indices"], [5, 6])
        self.assertEqual(info["counts"], {"match": 4, "mismatch": 1, "mixed": 1, "unknown": 1})
        for n, doc in enumerate(self.docs, 1):
            self.assertEqual(doc["review_required"], n in (5, 6))
            self.assertEqual(doc["exclude_from_findings"], n in (5, 6))
            self.assertTrue(doc["read_complete"])
        self.assertEqual(self.docs[4]["identity"], "mismatch")
        self.assertEqual(self.docs[5]["identity"], "mixed")
        self.assertEqual(info, annotate_identity(self.out, self.docs))

    def test_no_guess_from_frequency_of_mentions_or_ambiguous_samples(self):
        self.add("По иску ООО «Мост» к ООО «Дом»." * 100)
        self.add("ООО «Дом» признано банкротом.")
        self.add("ООО «Река» признано банкротом.")
        self.docs.append(dict(index=4, status="rejected"))
        info = annotate_identity(self.out, self.docs)
        self.assertIsNone(info["debtor"])
        self.assertEqual(info["counts"], {"unknown": 4})
        self.assertEqual(info["excluded_indices"], [])

    def test_guard_allows_current_batch(self):
        self.add("По делу о банкротстве АО «Пример»")
        self.add("АО «Пример» признано банкротом")
        source = (
            "import json, sys; from pathlib import Path; "
            "sys.path.insert(0, sys.argv[1]); "
            "from kad_batch import enforce_fresh; from kad_identity import annotate_identity; "
            "audit = dict(blocked_archive_access=0); enforce_fresh(Path.cwd(),audit); "
            "result = annotate_identity(Path.cwd(),json.loads(sys.argv[2])); "
            "print(json.dumps([result,audit]))"
        )
        out = subprocess.check_output(
            [sys.executable, "-IB", "-c", source, str(Path(__file__).resolve().parent), json.dumps(self.docs)],
            cwd=self.out,
            timeout=30,
        )
        result, audit = json.loads(out)
        self.assertEqual(result["counts"], {"match": 2})
        self.assertEqual(audit["blocked_archive_access"], 0)

    def test_changed_text_and_external_paths(self):
        self.add("Данные")
        original = self.texts / "0001.txt"
        original.write_text("Замена")
        with self.assertRaises(KadError):
            annotate_identity(self.out, self.docs)
        self.docs[0]["txt"] = "../другой-запуск/0001.txt"
        with self.assertRaises(KadError):
            annotate_identity(self.out, self.docs)

    def test_link_or_hardlink_cannot_supply_text(self):
        self.add("Текст")
        name = self.texts / "0001.txt"
        other = self.out / "outside.txt"
        name.rename(other)
        name.symlink_to(other)
        with self.assertRaises(KadError):
            annotate_identity(self.out, self.docs)
        name.unlink()
        os.link(other, name)
        with self.assertRaises(KadError):
            annotate_identity(self.out, self.docs)
