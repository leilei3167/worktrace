from scripts.ui_guard import audit


def test_guard_flags_undefined_token_and_unreviewed_colors(tmp_path):
    (tmp_path / 'theme.css').write_text(
        ':root{--ink:#111} :focus-visible{color:var(--ink)} @media(prefers-reduced-motion:reduce){}'
    )
    (tmp_path / 'page.css').write_text('button{color:var(--missing);background:#fff}')
    result = '\n'.join(audit(tmp_path))
    assert '--missing' in result
    assert '#fff' in result
    assert '--ink' not in result
    (tmp_path / 'page.css').write_text('button{color:var(--ink)}')
    assert not audit(tmp_path)
