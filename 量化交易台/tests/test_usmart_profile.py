import importlib.util
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

spec = importlib.util.spec_from_file_location("profile_store", Path(__file__).resolve().parents[1]/"usmart_profile.py")
store = importlib.util.module_from_spec(spec)
spec.loader.exec_module(store)


@unittest.skipUnless(os.name == "nt", "Windows DPAPI")
class ProfileTests(unittest.TestCase):
    def test_encrypted_save_update_and_forget(self):
        fields = {k: "synthetic-value-"+k for k in store.FIELDS}
        fields["password"] = "punctuation.! "
        with TemporaryDirectory() as directory:
            path = Path(directory)/"test.dpapi"
            self.assertEqual(store.load_profile(path), {})
            store.save_profile(fields,path)
            self.assertEqual(store.load_profile(path),fields)
            encrypted = path.read_bytes()
            self.assertTrue(all(v.encode() not in encrypted for v in fields.values()))
            fields["password"] = "different."
            store.save_profile(fields,path)
            self.assertNotEqual(path.read_bytes(), encrypted)
            self.assertEqual(store.load_profile(path),fields)
            path.write_bytes(path.read_bytes()[:32])
            with self.assertRaises(store.ProfileError):
                store.load_profile(path)
            store.forget_profile(path)
            self.assertEqual(store.load_profile(path), {})
