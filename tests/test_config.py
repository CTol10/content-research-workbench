import asyncio

import pytest

import config


def write_config(tmp_path, text):
    (tmp_path / "config.ini").write_text(text, encoding="utf-8")


def test_load_api_key_requires_exact_key_name(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    monkeypatch.delenv("MIMO_API_KEY", raising=False)
    write_config(tmp_path, "MIMO_API_KEY_BACKUP=sk-backup\nMIMO_API_KEY=sk-real\n")
    assert config._load_api_key("MIMO_API_KEY") == "sk-real"


def test_load_api_key_strips_inline_comments_and_quotes(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    monkeypatch.delenv("MIMO_API_KEY", raising=False)
    write_config(tmp_path, 'MIMO_API_KEY = "sk-quoted"  # my key\n')
    assert config._load_api_key("MIMO_API_KEY") == "sk-quoted"


def test_load_api_key_reads_sectioned_config_and_env_wins(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    write_config(tmp_path, "[keys]\nDEEPSEEK_API_KEY=sk-section\n")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    assert config._load_api_key("DEEPSEEK_API_KEY") == "sk-section"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env")
    assert config._load_api_key("DEEPSEEK_API_KEY") == "sk-env"


def test_login_save_all_writes_signal_files(tmp_path, monkeypatch):
    import main

    monkeypatch.setattr(config, "COOKIE_DIR", tmp_path)
    monkeypatch.setattr("cli.login.check_cookies", lambda platforms: ["douyin"])
    asyncio.run(main.login_save_all(["douyin"]))
    assert (tmp_path / ".douyin_login_done").read_text(encoding="utf-8") == "done"


def test_override_paths_restores_globals_on_error(tmp_path):
    original_output, original_video = config.OUTPUT_DIR, config.VIDEO_TEMP_DIR
    scoped = tmp_path / "scoped"
    with pytest.raises(RuntimeError):
        with config.override_paths(output_dir=scoped, video_temp_dir=scoped / "video"):
            assert config.OUTPUT_DIR == scoped
            assert config.VIDEO_TEMP_DIR == scoped / "video"
            raise RuntimeError("boom")
    assert (config.OUTPUT_DIR, config.VIDEO_TEMP_DIR) == (original_output, original_video)
