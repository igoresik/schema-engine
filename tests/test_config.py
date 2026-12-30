import json
import sys

import pytest

from schema_engine.config import (
    PRESETS,
    ConfigError,
    Settings,
    config_path,
    load_settings,
    parse_dotenv,
    redact,
    require_key,
    save_key,
    stored_key,
    update_config,
)


def settings_from(tmp_path, env=None, dotenv="", config=None, **overrides):
    dotenv_path = tmp_path / ".env"
    dotenv_path.write_text(dotenv, encoding="utf-8")
    config_file = tmp_path / "config.json"
    if config is not None:
        config_file.write_text(json.dumps(config), encoding="utf-8")
    return load_settings(
        env=env or {}, dotenv_path=dotenv_path, config_file=config_file, **overrides
    )


def test_defaults_to_local_ollama(tmp_path):
    s = settings_from(tmp_path)
    assert (s.provider, s.model, s.base_url, s.api_key) == (
        "ollama",
        "llama3.1",
        "http://localhost:11434",
        None,
    )


def test_presets_for_cloud_providers(tmp_path):
    openai = settings_from(tmp_path, env={"OPENAI_API_KEY": "sk-o"}, provider="openai")
    groq = settings_from(tmp_path, env={"GROQ_API_KEY": "gsk-g", "SCHEMA_ENGINE_PROVIDER": "GROQ"})
    assert (openai.model, openai.base_url, openai.api_key) == (
        "gpt-6-luna",
        "https://api.openai.com/v1",
        "sk-o",
    )
    assert (groq.provider, groq.model, groq.api_key) == (
        "groq",
        "openai/gpt-oss-120b",
        "gsk-g",
    )


def test_override_beats_env_beats_dotenv_beats_config_file(tmp_path):
    config = {"provider": "groq", "model": "from-file", "providers": {"groq": {"api_key": "f"}}}
    dotenv = "SCHEMA_ENGINE_MODEL=from-dotenv\nGROQ_API_KEY=d\n"
    only_file = settings_from(tmp_path, config=config)
    assert (only_file.provider, only_file.model, only_file.api_key) == ("groq", "from-file", "f")

    with_dotenv = settings_from(tmp_path, dotenv=dotenv, config=config)
    assert (with_dotenv.model, with_dotenv.api_key) == ("from-dotenv", "d")

    env = {"SCHEMA_ENGINE_MODEL": "from-env", "GROQ_API_KEY": "e"}
    with_env = settings_from(tmp_path, env=env, dotenv=dotenv, config=config)
    assert (with_env.model, with_env.api_key) == ("from-env", "e")

    flags = settings_from(
        tmp_path, env=env, dotenv=dotenv, config=config, model="from-flag", api_key="x"
    )
    assert (flags.model, flags.api_key) == ("from-flag", "x")


def test_provider_section_model_beats_top_level_model(tmp_path):
    config = {"model": "top", "providers": {"ollama": {"model": "section"}}}
    assert settings_from(tmp_path, config=config).model == "section"


def test_base_url_sources(tmp_path):
    assert settings_from(tmp_path, base_url="http://x:1/").base_url == "http://x:1"
    env = {"OLLAMA_BASE_URL": "http://gpu-box:11434"}
    assert settings_from(tmp_path, env=env).base_url == "http://gpu-box:11434"
    # OLLAMA_BASE_URL must not redirect a cloud provider.
    groq = settings_from(tmp_path, env={**env, "GROQ_API_KEY": "k"}, provider="groq")
    assert groq.base_url == "https://api.groq.com/openai/v1"
    proxy = settings_from(tmp_path, env={"SCHEMA_ENGINE_BASE_URL": "http://proxy/v1"})
    assert proxy.base_url == "http://proxy/v1"


def test_timeout_from_env_and_file(tmp_path):
    assert settings_from(tmp_path, env={"SCHEMA_ENGINE_TIMEOUT": "5"}).timeout == 5.0
    assert settings_from(tmp_path, config={"timeout": 12}).timeout == 12.0
    with pytest.raises(ConfigError, match="Invalid timeout"):
        settings_from(tmp_path, env={"SCHEMA_ENGINE_TIMEOUT": "soon"})
    for bad in ("0", "-5", "nan", "inf"):
        with pytest.raises(ConfigError, match="Invalid timeout"):
            settings_from(tmp_path, env={"SCHEMA_ENGINE_TIMEOUT": bad})
    with pytest.raises(ConfigError, match="Invalid timeout"):
        settings_from(tmp_path, config={"timeout": [5]})


def test_config_file_saved_with_a_bom(tmp_path):
    config = tmp_path / "config.json"
    config.write_text('{"provider": "groq"}', encoding="utf-8-sig")
    assert load_settings(env={}, dotenv_path=None, config_file=config).provider == "groq"


def test_unknown_provider(tmp_path):
    with pytest.raises(ConfigError, match="Unknown provider 'nope'"):
        settings_from(tmp_path, provider="nope")


def test_bad_config_file(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid JSON"):
        load_settings(env={}, dotenv_path=None, config_file=path)
    path.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ConfigError, match="JSON object"):
        load_settings(env={}, dotenv_path=None, config_file=path)


def test_dotenv_saved_with_a_bom(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_text("SCHEMA_ENGINE_PROVIDER=groq\n", encoding="utf-8-sig")
    settings = load_settings(env={}, dotenv_path=dotenv, config_file=tmp_path / "none.json")
    assert settings.provider == "groq"


def test_missing_dotenv_is_fine(tmp_path):
    s = load_settings(env={}, dotenv_path=tmp_path / "nope.env", config_file=tmp_path / "x")
    assert s.provider == "ollama"


def test_parse_dotenv():
    text = """
# comment
export OPENAI_API_KEY="sk-quoted"
GROQ_API_KEY='single'
SCHEMA_ENGINE_MODEL=llama3.1 # trailing comment
HASH_INSIDE=abc#def
QUOTED_COMMENT="sk-quoted" # my key
SINGLE_COMMENT='x y'   # note
not a pair
=no-key
EMPTY=
"""
    assert parse_dotenv(text) == {
        "OPENAI_API_KEY": "sk-quoted",
        "GROQ_API_KEY": "single",
        "SCHEMA_ENGINE_MODEL": "llama3.1",
        "HASH_INSIDE": "abc#def",
        "QUOTED_COMMENT": "sk-quoted",
        "SINGLE_COMMENT": "x y",
        "EMPTY": "",
    }


def test_redact_and_repr_never_show_the_key():
    assert redact(None) is None
    assert redact("") is None
    assert redact("short") == "***"
    assert redact("sk-1234567890abcd") == "sk-…abcd"
    s = Settings("openai", "m", "https://api.openai.com/v1", "sk-1234567890abcd")
    assert "1234567890" not in repr(s)
    assert "1234567890" not in str(s.redacted())


def test_require_key(tmp_path):
    with pytest.raises(ConfigError, match="OPENAI_API_KEY"):
        require_key(Settings("openai", "m", "u", None))
    assert require_key(Settings("openai", "m", "u", "sk-x")) == "sk-x"
    assert require_key(Settings("ollama", "m", "u", None)) is None


def test_config_path_honours_xdg(tmp_path):
    path = config_path({"XDG_CONFIG_HOME": str(tmp_path)})
    assert path == tmp_path / "schema-engine" / "config.json"
    assert config_path({}).parts[-3:] == (".config", "schema-engine", "config.json")


@pytest.mark.parametrize(
    "text", ['{"providers": []}', '{"providers": {"ollama": 1}}', '{"provider": 5}']
)
def test_config_file_with_the_wrong_types(tmp_path, text):
    config = tmp_path / "config.json"
    config.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_settings(env={}, dotenv_path=None, config_file=config)


def test_temperature_per_provider():
    assert PRESETS["ollama"].temperature == 0.0
    assert PRESETS["groq"].temperature == 0.0
    assert PRESETS["openai"].temperature is None


def test_key_saved_in_the_app_is_the_last_source(tmp_path, memory_keyring):
    save_key("groq", "gsk-from-app")
    assert settings_from(tmp_path, provider="groq").api_key == "gsk-from-app"
    env = {"GROQ_API_KEY": "gsk-from-env"}
    assert settings_from(tmp_path, env=env, provider="groq").api_key == "gsk-from-env"
    assert settings_from(tmp_path, provider="ollama").api_key is None

    save_key("groq", "")
    save_key("groq", None)
    assert memory_keyring.saved == {}
    assert stored_key("groq") is None


def test_no_password_store_means_no_key(monkeypatch):
    import keyring
    from keyring.backends.fail import Keyring as NoStore

    keyring.set_keyring(NoStore())
    assert stored_key("groq") is None
    monkeypatch.setitem(sys.modules, "keyring", None)
    assert stored_key("groq") is None


def test_update_config_keeps_other_values(tmp_path):
    path = tmp_path / "cfg" / "config.json"
    update_config({"provider": "groq"}, path=path)
    update_config({"model": "qwen/qwen3.8-27b", "base_url": ""}, provider="groq", path=path)
    update_config({"model": "llama3.1"}, provider="ollama", path=path)
    update_config({"model": None}, provider="ollama", path=path)
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "provider": "groq",
        "providers": {"groq": {"model": "qwen/qwen3.8-27b"}, "ollama": {}},
    }
    settings = load_settings(env={}, dotenv_path=None, config_file=path)
    assert (settings.provider, settings.model) == ("groq", "qwen/qwen3.8-27b")
