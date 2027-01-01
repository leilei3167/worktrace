"""Check console design constraints without inspecting user data or build output."""

import re
from pathlib import Path


def audit(root: Path) -> list[str]:
    files = {
        path: path.read_text(encoding='utf-8')
        for path in root.rglob('*')
        if path.suffix in {'.css', '.tsx'} and not path.name.endswith('.test.tsx')
    }
    css = '\n'.join(text for path, text in files.items() if path.suffix == '.css')
    tokens = set(re.findall(r'(--[\w-]+)\s*:', css))
    errors = []
    for marker in (':focus-visible', 'prefers-reduced-motion'):
        if marker not in css:
            errors.append(f'Missing {marker}')
    for path, text in files.items():
        for n, line in enumerate(text.splitlines(), 1):
            for name in re.findall(r'var\(\s*(--[\w-]+)\s*\)', line):
                if name not in tokens:
                    errors.append(f'{path.name}:{n}: undefined token {name}')
            if path.name != 'theme.css':
                for color in re.findall(r'#[0-9a-fA-F]{3,8}\b|\b(?:rgb|hsl)a?\(', line):
                    errors.append(f'{path.name}:{n}: move {color} to theme.css')
            if re.search(r'[\U0001f300-\U0001faff]', line):
                errors.append(f'{path.name}:{n}: use a Lucide icon')
    return errors


if __name__ == '__main__':
    findings = audit(Path(__file__).resolve().parents[1] / 'frontend' / 'src')
    if findings:
        raise SystemExit('\n'.join(findings))
    print('UI guard passed')
