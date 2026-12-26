import json
import pytest
from datetime import datetime
from unittest.mock import Mock, patch
from sqlmodel import Session

from keep.api.core.dependencies import SINGLE_TENANT_UUID
from keep.api.models.db.provider import Provider
from keep.providers.base.provider_exceptions import ProviderMethodException
from keep.providers.providers_factory import ProviderConfigurationException
from keep.exceptions.provider_exception import ProviderException
from tests.fixtures.client import client, setup_api_key, test_app  # noqa

VALID_API_KEY = "valid_api_key"


@pytest.fixture
def mock_provider_in_db(db_session: Session):
    """Create a mock provider in the database."""
    provider = Provider(
        id="test_provider_id",
        tenant_id=SINGLE_TENANT_UUID,
        name="test_provider",
        description="Test provider",
        type="mock",
        installed_by="test_user",
        installation_time=datetime.now(),
        configuration_key="test_secret_key",
        validatedScopes={},
        consumer=False,
        pulling_enabled=True,
        last_pull_time=None,
        provider_metadata={},
    )
    db_session.add(provider)
    db_session.commit()
    return provider


@pytest.mark.parametrize("test_app", ["NO_AUTH"], indirect=True)
class TestInvokeProviderMethod:
    """Test cases for the invoke_provider_method endpoint."""

    @patch("keep.api.routes.providers.IdentityManagerFactory.get_auth_verifier")
    @patch("keep.api.routes.providers.SecretManagerFactory.get_secret_manager")
    @patch("keep.api.routes.providers.ProvidersFactory.get_provider")
    def test_invoke_method_success(
        self,
        mock_get_provider,
        mock_secret_manager_factory,
        mock_auth_verifier,
        client,
        mock_provider_in_db,
        db_session,
        test_app,
    ):
        """Test successful method invocation."""
        # Setup API key
        setup_api_key(
            db_session, VALID_API_KEY, tenant_id=SINGLE_TENANT_UUID, role="admin"
        )

        # Setup mocks
        mock_auth_entity = Mock()
        mock_auth_entity.tenant_id = SINGLE_TENANT_UUID
        mock_auth_verifier.return_value = lambda: mock_auth_entity

        mock_secret_manager = Mock()
        mock_secret_manager.read_secret.return_value = {
            "authentication": {"key": "value"}
        }
        mock_secret_manager_factory.return_value = mock_secret_manager

        mock_provider_instance = Mock()
        mock_provider_instance.test_method.return_value = {"result": "success"}
        mock_get_provider.return_value = mock_provider_instance

        # Make request
        response = client.post(
            f"/providers/{mock_provider_in_db.id}/invoke/test_method",
            json={"param1": "value1", "param2": "value2"},
            headers={"x-api-key": VALID_API_KEY},
        )

        # Assertions
        assert response.status_code == 200
        assert response.json() == {"result": "success"}
        mock_provider_instance.test_method.assert_called_once_with(
            param1="value1", param2="value2"
        )

    @patch("keep.api.routes.providers.IdentityManagerFactory.get_auth_verifier")
    def test_invoke_method_provider_not_found(
        self, mock_auth_verifier, client, db_session, test_app
    ):
        """Test method invocation when provider is not found."""
        # Setup API key
        setup_api_key(
            db_session, VALID_API_KEY, tenant_id=SINGLE_TENANT_UUID, role="admin"
        )

        # Setup mocks
        mock_auth_entity = Mock()
        mock_auth_entity.tenant_id = SINGLE_TENANT_UUID
        mock_auth_verifier.return_value = lambda: mock_auth_entity

        # Make request with non-existent provider
        response = client.post(
            "/providers/non_existent_provider/invoke/test_method",
            json={"param1": "value1"},
            headers={"x-api-key": VALID_API_KEY},
        )

        # Assertions
        assert response.status_code == 404
        assert "Provider not found" in response.json()["detail"]

    @patch("keep.api.routes.providers.IdentityManagerFactory.get_auth_verifier")
    @patch("keep.api.routes.providers.SecretManagerFactory.get_secret_manager")
    @patch("keep.api.routes.providers.ProvidersFactory.get_provider")
    def test_invoke_method_not_found(
        self,
        mock_get_provider,
        mock_secret_manager_factory,
        mock_auth_verifier,
        client,
        mock_provider_in_db,
        db_session,
        test_app,
    ):
        """Test method invocation when method doesn't exist on provider."""
        # Setup API key
        setup_api_key(
            db_session, VALID_API_KEY, tenant_id=SINGLE_TENANT_UUID, role="admin"
        )

        # Setup mocks
        mock_auth_entity = Mock()
        mock_auth_entity.tenant_id = SINGLE_TENANT_UUID
        mock_auth_verifier.return_value = lambda: mock_auth_entity

        mock_secret_manager = Mock()
        mock_secret_manager.read_secret.return_value = {
            "authentication": {"key": "value"}
        }
        mock_secret_manager_factory.return_value = mock_secret_manager

        mock_provider_instance = Mock()
        # Method doesn't exist on provider
        del mock_provider_instance.non_existent_method
        mock_get_provider.return_value = mock_provider_instance

        # Make request
        response = client.post(
            f"/providers/{mock_provider_in_db.id}/invoke/non_existent_method",
            json={"param1": "value1"},
            headers={"x-api-key": VALID_API_KEY},
        )

        # Assertions
        assert response.status_code == 400
        assert "Method not found" in response.json()["detail"]

    @patch("keep.api.routes.providers.IdentityManagerFactory.get_auth_verifier")
    @patch("keep.api.routes.providers.SecretManagerFactory.get_secret_manager")
    @patch("keep.api.routes.providers.ProvidersFactory.get_provider")
    def test_invoke_method_provider_configuration_exception(
        self,
        mock_get_provider,
        mock_secret_manager_factory,
        mock_auth_verifier,
        client,
        mock_provider_in_db,
        db_session,
        test_app,
    ):
        """Test method invocation when provider configuration is invalid."""
        # Setup API key
        setup_api_key(
            db_session, VALID_API_KEY, tenant_id=SINGLE_TENANT_UUID, role="admin"
        )

        # Setup mocks
        mock_auth_entity = Mock()
        mock_auth_entity.tenant_id = SINGLE_TENANT_UUID
        mock_auth_verifier.return_value = lambda: mock_auth_entity

        mock_secret_manager = Mock()
        mock_secret_manager.read_secret.return_value = {
            "authentication": {"key": "value"}
        }
        mock_secret_manager_factory.return_value = mock_secret_manager

        # Provider factory raises configuration exception
        mock_get_provider.side_effect = ProviderConfigurationException("Invalid config")

        # Make request
        response = client.post(
            f"/providers/{mock_provider_in_db.id}/invoke/test_method",
            json={"param1": "value1"},
            headers={"x-api-key": VALID_API_KEY},
        )

        # Assertions
        assert response.status_code == 400
        assert "Invalid config" in response.json()["detail"]

    @patch("keep.api.routes.providers.IdentityManagerFactory.get_auth_verifier")
    @patch("keep.api.routes.providers.SecretManagerFactory.get_secret_manager")
    @patch("keep.api.routes.providers.ProvidersFactory.get_provider")
    def test_invoke_method_provider_method_exception(
        self,
        mock_get_provider,
        mock_secret_manager_factory,
        mock_auth_verifier,
        client,
        mock_provider_in_db,
        db_session,
        test_app,
    ):
        """Test method invocation when provider method raises ProviderMethodException."""
        # Setup API key
        setup_api_key(
            db_session, VALID_API_KEY, tenant_id=SINGLE_TENANT_UUID, role="admin"
        )

        # Setup mocks
        mock_auth_entity = Mock()
        mock_auth_entity.tenant_id = SINGLE_TENANT_UUID
        mock_auth_verifier.return_value = lambda: mock_auth_entity

        mock_secret_manager = Mock()
        mock_secret_manager.read_secret.return_value = {
            "authentication": {"key": "value"}
        }
        mock_secret_manager_factory.return_value = mock_secret_manager

        mock_provider_instance = Mock()
        mock_provider_instance.test_method.side_effect = ProviderMethodException(
            "Method failed", status_code=422
        )
        mock_get_provider.return_value = mock_provider_instance

        # Make request
        response = client.post(
            f"/providers/{mock_provider_in_db.id}/invoke/test_method",
            json={"param1": "value1"},
            headers={"x-api-key": VALID_API_KEY},
        )

        # Assertions
        assert response.status_code == 422
        assert "Method failed" in response.json()["detail"]

    @patch("keep.api.routes.providers.IdentityManagerFactory.get_auth_verifier")
    @patch("keep.api.routes.providers.ProvidersFactory.get_provider")
    def test_invoke_method_default_provider(
        self, mock_get_provider, mock_auth_verifier, client, db_session, test_app
    ):
        """Test method invocation with default provider (not in database)."""
        # Setup API key
        setup_api_key(
            db_session, VALID_API_KEY, tenant_id=SINGLE_TENANT_UUID, role="admin"
        )

        # Setup mocks
        mock_auth_entity = Mock()
        mock_auth_entity.tenant_id = SINGLE_TENANT_UUID
        mock_auth_verifier.return_value = lambda: mock_auth_entity

        mock_provider_instance = Mock()
        mock_provider_instance.test_method.return_value = {"result": "default_success"}
        mock_get_provider.return_value = mock_provider_instance

        # Make request with default provider
        response = client.post(
            "/providers/default-test/invoke/test_method",
            json={
                "param1": "value1",
            },
            headers={"x-api-key": VALID_API_KEY},
        )

        # Assertions
        assert response.status_code == 200
        assert response.json() == {"result": "default_success"}

    @patch("keep.api.routes.providers.IdentityManagerFactory.get_auth_verifier")
    @patch("keep.api.routes.providers.SecretManagerFactory.get_secret_manager")
    @patch("keep.api.routes.providers.ProvidersFactory.get_provider")
    def test_invoke_method_invalid_parameters(
        self,
        mock_get_provider,
        mock_secret_manager_factory,
        mock_auth_verifier,
        client,
        mock_provider_in_db,
        db_session,
        test_app,
    ):
        """Test method invocation with invalid parameters."""
        # Setup API key
        setup_api_key(
            db_session, VALID_API_KEY, tenant_id=SINGLE_TENANT_UUID, role="admin"
        )

        # Setup mocks
        mock_auth_entity = Mock()
        mock_auth_entity.tenant_id = SINGLE_TENANT_UUID
        mock_auth_verifier.return_value = lambda: mock_auth_entity

        mock_secret_manager = Mock()
        mock_secret_manager.read_secret.return_value = {
            "authentication": {"key": "value"}
        }
        mock_secret_manager_factory.return_value = mock_secret_manager

        mock_provider_instance = Mock()
        mock_provider_instance.test_method.side_effect = TypeError(
            "Invalid parameter type"
        )
        mock_get_provider.return_value = mock_provider_instance

        # Make request
        response = client.post(
            f"/providers/{mock_provider_in_db.id}/invoke/test_method",
            json={"param1": "value1"},
            headers={"x-api-key": VALID_API_KEY},
        )

        # Assertions
        assert response.status_code == 400
        assert "Invalid parameter type" in response.json()["detail"]

    @patch("keep.api.routes.providers.IdentityManagerFactory.get_auth_verifier")
    @patch("keep.api.routes.providers.SecretManagerFactory.get_secret_manager")
    @patch("keep.api.routes.providers.ProvidersFactory.get_provider")
    def test_invoke_method_provider_exception(
        self,
        mock_get_provider,
        mock_secret_manager_factory,
        mock_auth_verifier,
        client,
        mock_provider_in_db,
        db_session,
        test_app,
    ):
        """Test method invocation with invalid parameters."""
        # Setup API key
        setup_api_key(
            db_session, VALID_API_KEY, tenant_id=SINGLE_TENANT_UUID, role="admin"
        )

        # Setup mocks
        mock_auth_entity = Mock()
        mock_auth_entity.tenant_id = SINGLE_TENANT_UUID
        mock_auth_verifier.return_value = lambda: mock_auth_entity

        mock_secret_manager = Mock()
        mock_secret_manager.read_secret.return_value = {
            "authentication": {"key": "value"}
        }
        mock_secret_manager_factory.return_value = mock_secret_manager

        mock_provider_instance = Mock()
        mock_provider_instance.test_method.side_effect = ProviderException(
            "chat_id is required"
        )
        mock_get_provider.return_value = mock_provider_instance

        # Make request
        response = client.post(
            f"/providers/{mock_provider_in_db.id}/invoke/test_method",
            json={"param1": "value1"},
            headers={"x-api-key": VALID_API_KEY},
        )

        # Assertions
        assert response.status_code == 400
        assert "chat_id is required" in response.json()["detail"]


@pytest.mark.parametrize("test_app", ["NO_AUTH"], indirect=True)
def test_prometheus_provider_dto_redacts_alertmanager_password(
    db_session, client, test_app, monkeypatch
):
    provider = Provider(
        id="prometheus-secure",
        tenant_id=SINGLE_TENANT_UUID,
        name="prometheus-secure",
        description=None,
        type="prometheus",
        installed_by="tests@keephq.dev",
        installation_time=datetime.utcnow(),
        configuration_key="prometheus-secure-secret",
        validatedScopes={},
        provider_metadata={},
    )
    db_session.add(provider)
    db_session.commit()
    secret_manager = Mock()
    secret_manager.read_secret.return_value = {
        "authentication": {
            "alertmanager_url": "https://alertmanager.example.com",
            "alertmanager_username": "alertmanager-user",
            "alertmanager_password": "secret-password",
        }
    }
    monkeypatch.setattr(
        "keep.providers.providers_factory.SecretManagerFactory.get_secret_manager",
        lambda context_manager: secret_manager,
    )

    client.headers.update({"x-api-key": "some-key"})
    response = client.get("/providers")

    assert response.status_code == 200
    installed = next(
        item
        for item in response.json()["installed_providers"]
        if item["id"] == "prometheus-secure"
    )
    assert installed["alertmanager_configured"] is True
    authentication = installed["details"]["authentication"]
    assert "alertmanager_password" not in authentication
    assert authentication["alertmanager_username"] == "alertmanager-user"
    assert "secret-password" not in response.text


def test_prometheus_edit_preserves_redacted_alertmanager_password(
    db_session, monkeypatch
):
    from keep.providers.providers_service import ProvidersService

    provider = Provider(
        id="prometheus-secure",
        tenant_id=SINGLE_TENANT_UUID,
        name="prometheus-secure",
        description=None,
        type="prometheus",
        installed_by="tests@keephq.dev",
        installation_time=datetime.utcnow(),
        configuration_key="prometheus-secure-secret",
        validatedScopes={},
        provider_metadata={},
    )
    db_session.add(provider)
    db_session.commit()
    secret_manager = Mock()
    secret_manager.read_secret.return_value = {
        "authentication": {"alertmanager_password": "secret-password"}
    }
    monkeypatch.setattr(
        "keep.providers.providers_service.SecretManagerFactory.get_secret_manager",
        lambda context_manager: secret_manager,
    )
    provider_instance = Mock()
    provider_instance.validate_scopes.return_value = {}
    monkeypatch.setattr(
        "keep.providers.providers_service.ProvidersFactory.get_provider",
        lambda *args: provider_instance,
    )

    result = ProvidersService.update_provider(
        SINGLE_TENANT_UUID,
        provider.id,
        {"alertmanager_url": "https://alertmanager.example.com"},
        "tests@keephq.dev",
        db_session,
    )

    written = json.loads(secret_manager.write_secret.call_args.kwargs["secret_value"])
    assert written["authentication"]["alertmanager_password"] == "secret-password"
    assert "alertmanager_password" not in result["details"]["authentication"]



@pytest.mark.parametrize("test_app", ["NO_AUTH"], indirect=True)
def test_install_provider_route_redacts_alertmanager_password(
    db_session, client, test_app, monkeypatch
):
    provider_instance = Mock()
    provider_instance.validate_scopes.return_value = {}
    provider_instance.get_provider_metadata.return_value = {}
    provider_instance.is_consumer = False
    monkeypatch.setattr(
        "keep.providers.providers_service.ProvidersFactory.get_provider",
        lambda *args: provider_instance,
    )
    secret_manager = Mock()
    monkeypatch.setattr(
        "keep.providers.providers_service.SecretManagerFactory.get_secret_manager",
        lambda context_manager: secret_manager,
    )
    client.headers.update({"x-api-key": "some-key"})

    response = client.post(
        "/providers/install",
        json={
            "provider_id": "prometheus",
            "provider_name": "Prometheus secure",
            "provider_type": "prometheus",
            "alertmanager_url": "https://alertmanager.example.com",
            "alertmanager_password": "secret-password",
        },
    )

    assert response.status_code == 200
    assert "secret-password" not in response.text
    assert "alertmanager_password" not in response.json()["details"]["authentication"]
    written = json.loads(secret_manager.write_secret.call_args.kwargs["secret_value"])
    assert written["authentication"]["alertmanager_password"] == "secret-password"
