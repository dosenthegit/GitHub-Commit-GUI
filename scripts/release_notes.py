"""Write the tagged version's changelog entry for GitHub Releases."""
import re
import sys
from pathlib import Path

tag, output = sys.argv[1:]
version = re.escape(tag.removeprefix('v'))
changelog = Path('CHANGELOG.md').read_text(encoding='utf-8')
section = re.search(
    rf'^##[ \t]+\[?{version}\]?(?=[ \t]|$)[^\n]*\n(.*?)(?=^##[ \t]|\Z)',
    changelog,
    re.MULTILINE | re.DOTALL,
)
notes = section.group(1).strip() if section else ''
Path(output).write_text(notes + '\n' if notes else '', encoding='utf-8')
