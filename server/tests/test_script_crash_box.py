"""Which Altium exception reports the bridge may close after stopping a stuck script."""

import unittest

import main

AV = ("Access violation at address 00000001CA81B267 in module 'ScriptingSystem.DLL'. "
      "Read of address 0000000000000000 at 00000001CA81B267.")


class ScriptCrashBox(unittest.TestCase):
    def test_scripting_engine_access_violation(self):
        self.assertTrue(main._is_script_crash_box("TShowException", "Error", AV))

    def test_other_module_is_left_to_the_user(self):
        text = AV.replace("ScriptingSystem.DLL", "PCB.DLL")
        self.assertFalse(main._is_script_crash_box("TShowException", "Error", text))

    def test_other_box_kinds_are_left_alone(self):
        self.assertFalse(main._is_script_crash_box("TMessageForm", "Error", AV))
        self.assertFalse(main._is_script_crash_box("TShowException", "Warning", AV))
        self.assertFalse(main._is_script_crash_box("TShowException", "Error", "Out of memory"))


if __name__ == "__main__":
    unittest.main()
