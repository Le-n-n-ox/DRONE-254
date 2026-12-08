from __future__ import annotations

from pathlib import Path

from app import config


def test_parse_env_file_reads_values_and_strips_quotes(tmp_path: Path) -> None:
    path = tmp_path / ".env.txt"
    path.write_text(
        "\n".join(
            [
                "ELEVENLABS_API_KEY=abc123",
                'SPACED =  padded value  ',
                'QUOTED="hello world"',
                "SINGLE='single value'",
                "EMPTY=",
                "NOT A LINE",
                "lowercase=ignored",
                "A=B=C",
                "  INDENTED = yes  ",
                "",
            ]
        ),
        encoding="utf-8",
    )

    parsed = config.parse_env_file(path)

    assert parsed["ELEVENLABS_API_KEY"] == "abc123"
    assert parsed["SPACED"] == "padded value"
    assert parsed["QUOTED"] == "hello world"
    assert parsed["SINGLE"] == "single value"
    assert "EMPTY" not in parsed
    assert "NOT A LINE" not in parsed
    assert "lowercase" not in parsed
    assert parsed["A"] == "B=C"
    assert parsed["INDENTED"] == "yes"


def test_parse_env_file_missing_path_is_empty(tmp_path: Path) -> None:
    assert config.parse_env_file(tmp_path / "does-not-exist.env") == {}


def test_load_env_env_overrides_env_txt(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(config, "ROOT", tmp_path)
    (tmp_path / ".env.txt").write_text("A=from_txt\nB=keep\n", encoding="utf-8")
    (tmp_path / ".env").write_text("A=from_env\nEMPTY=\n", encoding="utf-8")

    env = config.load_env()

    assert env["A"] == "from_env"
    assert env["B"] == "keep"
    assert "EMPTY" not in env


def test_load_env_missing_files_is_empty(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(config, "ROOT", tmp_path)
    assert config.load_env() == {}


def test_parse_env_file_crlf(tmp_path: Path) -> None:
    path = tmp_path / ".env.txt"
    path.write_bytes(b"CRLF_LINE=one\r\nANOTHER=two\r\n")
    assert config.parse_env_file(path) == {"CRLF_LINE": "one", "ANOTHER": "two"}