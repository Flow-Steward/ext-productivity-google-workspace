from __future__ import annotations

import pytest
from conftest import HOST_CONTRACT_VERSION, ROOT_STEP_SCOPE


def _payload(**configuration):
    return {
        "contract_version": HOST_CONTRACT_VERSION,
        "runtime_context": dict(ROOT_STEP_SCOPE),
        "mode": "action",
        "action": {
            "action_id": "get_picker_bootstrap",
            "target": {
                "connection": {
                    "config": {
                        "oauth": {
                            "lifecycle_status": "connected",
                            "verified_email": "person@example.test",
                        }
                    },
                    "oauth_configuration": {
                        "client_id": "picker-client.apps.googleusercontent.com",
                        "picker_api_key": "AIza-picker-browser-key",
                        "picker_app_id": "123456789",
                        "picker_origin": "https://flow-steward.example.test",
                        **configuration,
                    },
                },
            },
        },
    }


def test_picker_bootstrap_projects_only_declared_browser_configuration() -> None:
    import picker

    payload = _payload()
    payload["action"]["target"]["connection"]["secrets"] = {
        "access_token": "must-not-leak",
        "refresh_token": "must-not-leak",
        "client_secret": "must-not-leak",
    }

    response = picker.handle_picker_bootstrap(payload)

    assert response == {
        "ok": True,
        "result": {
            "client_id": "picker-client.apps.googleusercontent.com",
            "developer_key": "AIza-picker-browser-key",
            "app_id": "123456789",
            "origin": "https://flow-steward.example.test",
            "email_hint": "person@example.test",
            "scope": "https://www.googleapis.com/auth/drive.file",
        },
    }
    assert "must-not-leak" not in repr(response)


SECRET_VALUES = (
    "picker-client.apps.googleusercontent.com",
    "AIza-picker-browser-key",
    "123456789",
    "flow-steward.example.test",
)


def _error_response(message: str) -> dict:
    return {
        "ok": False,
        "result": {},
        "error_code": "invalid_payload",
        "error": message,
        "errors": [{"code": "invalid_payload", "message": message}],
    }


@pytest.mark.parametrize(
    ("configuration", "message"),
    [
        (
            {"client_id": ""},
            "Google Picker configuration is incomplete: missing or empty client_id",
        ),
        (
            {"picker_api_key": ""},
            "Google Picker configuration is incomplete: missing or empty picker_api_key",
        ),
        (
            {"picker_app_id": "not-numeric"},
            (
                "Google Picker configuration is invalid: picker_app_id must contain digits only "
                "(the numeric Google Cloud project number)"
            ),
        ),
        *(
            (
                {"picker_origin": origin},
                (
                    "Google Picker configuration is invalid: picker_origin must be a bare "
                    "https origin without path, query, fragment or credentials"
                ),
            )
            for origin in (
                "http://flow-steward.example.test",
                "https://user@example.test",
                "https://example.test/path",
                "https://example.test?query=1",
                "https://[invalid",
            )
        ),
    ],
)
def test_picker_bootstrap_fails_closed_with_specific_diagnosis(
    configuration, message, capsys
) -> None:
    import picker

    response = picker.handle_picker_bootstrap(_payload(**configuration))

    assert response == _error_response(message)
    log = capsys.readouterr().err
    assert log == f"google-workspace picker warning: {message}\n"
    for value in SECRET_VALUES:
        assert value not in repr(response)
        assert value not in log


@pytest.mark.parametrize("configuration", [None, {}, "not-a-mapping"])
def test_picker_bootstrap_reports_empty_host_configuration(configuration, capsys) -> None:
    import picker

    payload = _payload()
    connection = payload["action"]["target"]["connection"]
    if configuration is None:
        del connection["oauth_configuration"]
    else:
        connection["oauth_configuration"] = configuration

    response = picker.handle_picker_bootstrap(payload)

    message = "Google Picker configuration is unavailable: host passed empty oauth_configuration"
    assert response == _error_response(message)
    assert capsys.readouterr().err == f"google-workspace picker warning: {message}\n"


def test_picker_bootstrap_lists_every_missing_field_by_name_only(capsys) -> None:
    import picker

    payload = _payload()
    payload["action"]["target"]["connection"]["oauth_configuration"] = {
        "picker_api_key": "AIza-picker-browser-key",
    }

    response = picker.handle_picker_bootstrap(payload)

    assert response["error"] == (
        "Google Picker configuration is incomplete: missing or empty "
        "client_id, picker_app_id, picker_origin"
    )
    log = capsys.readouterr().err
    assert "AIza-picker-browser-key" not in repr(response)
    assert "AIza-picker-browser-key" not in log


def test_picker_bootstrap_does_not_read_undeclared_legacy_locations() -> None:
    import picker

    response = picker.handle_picker_bootstrap(
        {
            "contract_version": HOST_CONTRACT_VERSION,
            "runtime_context": dict(ROOT_STEP_SCOPE),
            "mode": "action",
            "action": {
                "action_id": "get_picker_bootstrap",
                "target": {
                    "connection": {
                        "verified_email": "person@example.test",
                        "config": {"oauth": {"connected_email": "legacy@example.test"}},
                        "oauth_metadata": {
                            "client_id": "legacy-client",
                            "picker_api_key": "legacy-key",
                            "picker_app_id": "123",
                            "picker_origin": "https://legacy.example.test",
                        },
                    },
                },
            },
        }
    )

    assert response["ok"] is False
    assert "legacy-client" not in repr(response)


def test_picker_bootstrap_does_not_read_legacy_top_level_target() -> None:
    import picker

    payload = _payload()
    payload["target"] = payload["action"].pop("target")

    response = picker.handle_picker_bootstrap(payload)

    assert response["ok"] is False
    assert response["error_code"] == "invalid_payload"
    assert "picker-client" not in repr(response)
