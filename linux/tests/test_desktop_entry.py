import ast
from pathlib import Path
import unittest


class DesktopEntryTests(unittest.TestCase):
    def encoder(self):
        # Load only function definitions; testing must never install a host entry.
        source=Path(__file__).resolve().parents[1]/'install-desktop.py'
        tree=ast.parse(source.read_text(encoding='utf-8'))
        tree.body=[node for node in tree.body if isinstance(node,ast.FunctionDef)]
        scope={};exec(compile(tree,str(source),'exec'),scope)
        encode=scope.get('encode_exec_argument')
        self.assertTrue(callable(encode),'Desktop Entry two-layer encoder is missing')
        return encode

    def test_exec_escapes_both_desktop_string_and_argument_layers(self):
        encode=self.encoder()
        expected='"a'+'\\'*4+'b'+'\\'*2+'$c'+'\\'*2+'`d'+'\\'*2+'"e%%f 中文 space"'
        self.assertEqual(encode('a\\b$c`d"e%f 中文 space'),expected)

    def test_control_characters_cannot_create_another_desktop_key(self):
        encode=self.encoder()
        for path in ('bad\nExec=other','bad\rHidden=true','bad\x00name'):
            with self.assertRaises(ValueError):encode(path)

    def test_script_path_is_an_argument_to_fixed_system_shell(self):
        source=Path(__file__).resolve().parents[1]/'install-desktop.py'
        tree=ast.parse(source.read_text(encoding='utf-8'))
        tree.body=[node for node in tree.body if isinstance(node,ast.FunctionDef)]
        scope={};exec(compile(tree,str(source),'exec'),scope)
        command=scope.get('desktop_exec')
        self.assertTrue(callable(command),'Use a fixed executable so GIO can validate percent paths before field expansion')
        self.assertEqual(command('/home/路径 with 100%/start.sh'),'/bin/sh "/home/路径 with 100%%/start.sh"')


if __name__=='__main__':unittest.main()
