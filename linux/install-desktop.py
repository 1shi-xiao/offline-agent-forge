"""Install only a current-user desktop entry; keep the unpacked application in place."""
import os
from pathlib import Path
import subprocess


def encode_exec_argument(value):
    if any(c in value for c in ('\n','\r','\x00')):
        raise ValueError('Installation path contains unsupported control characters')
    # First quote the Exec argument, then escape backslashes in the Desktop
    # Entry string layer. The specification requires four for a literal slash.
    argument=value.replace('\\','\\\\').replace('"','\\"').replace('`','\\`').replace('$','\\$').replace('%','%%')
    return '"'+argument.replace('\\','\\\\')+'"'


def desktop_exec(script):
    # GIO validates argv[0] before expanding %% field codes. Keep the executable
    # fixed and put the absolute script path in argv[1], never in a shell -c.
    return '/bin/sh '+encode_exec_argument(script)


root=Path(__file__).resolve().parent
value=os.environ.get('XDG_DATA_HOME')
if value is not None and (not value or not Path(value).is_absolute()):raise ValueError('XDG_DATA_HOME must be absolute')
applications=(Path(value) if value is not None else Path.home()/'.local/share')/'applications'
applications.mkdir(parents=True,exist_ok=True)
launch=desktop_exec(str(root/'start.sh'))
entry='[Desktop Entry]\nType=Application\nName=Inner Harness\nName[zh_CN]=Inner Harness 内网工作台\nComment=本机智能体办公工作台\nExec='+launch+'\nTerminal=false\nCategories=Office;Utility;\nStartupNotify=false\n'
target=applications/'inner-harness.desktop'
if target.is_symlink():raise ValueError('Desktop entry must not be a link')
target.write_text(entry,encoding='utf-8');target.chmod(0o700)
print('已添加当前用户应用菜单入口。请保留解压目录；配置与任务保存在用户数据目录。')
