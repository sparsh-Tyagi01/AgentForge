"""AWS Secrets Manager storage with a tenant-derived locator and pinned version reads."""

from datetime import datetime
from functools import lru_cache
from typing import Protocol, cast
from uuid import UUID

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import ValidationError

from app.modules.integrations.actions.bindings import credential_name
from app.modules.integrations.actions.contracts import ActionCredential
from app.modules.integrations.provider import Credential


class VaultUnavailable(Exception):
    pass


class MissingCredential(Exception):
    pass


class SecretsManager(Protocol):
    def create_secret(self, **kwargs: str) -> dict[str, object]: ...
    def put_secret_value(self, **kwargs: str) -> dict[str, object]: ...
    def get_secret_value(self, **kwargs: str) -> dict[str, object]: ...
    def describe_secret(self, *, SecretId: str) -> dict[str, object]: ...
    def delete_secret(self, *, SecretId: str, RecoveryWindowInDays: int) -> dict[str, object]: ...


class CredentialVault:
    def __init__(self, namespace: str, kms_key_arn: str, client: SecretsManager) -> None:
        self.namespace = namespace
        self.kms_key_arn = kms_key_arn
        self.client = client

    def _name(self, organization_id: UUID, connection_id: UUID) -> str:
        return f"{self.namespace}/connections/{organization_id}/{connection_id}/oauth"

    def reference(self, organization_id: UUID, connection_id: UUID) -> str:
        return "secret://" + self._name(organization_id, connection_id)

    def write(
        self,
        organization_id: UUID,
        connection_id: UUID,
        version: UUID,
        credential: Credential,
        *,
        create: bool = False,
    ) -> None:
        name = self._name(organization_id, connection_id)
        params = {
            "ClientRequestToken": version.hex,
            "SecretString": credential.to_secret_string(),
        }
        try:
            result = (
                self.client.create_secret(Name=name, KmsKeyId=self.kms_key_arn, **params)
                if create
                else self.client.put_secret_value(SecretId=name, **params)
            )
            if result.get("VersionId") != version.hex:
                raise VaultUnavailable
        except (BotoCoreError, ClientError):
            raise VaultUnavailable from None

    def read(self, organization_id: UUID, connection_id: UUID, version: UUID) -> Credential:
        try:
            result = self.client.get_secret_value(
                SecretId=self._name(organization_id, connection_id), VersionId=version.hex
            )
            secret = result.get("SecretString")
            if result.get("VersionId") != version.hex or not isinstance(secret, str):
                raise VaultUnavailable
            return Credential.model_validate_json(secret)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
                raise MissingCredential from None
            raise VaultUnavailable from None
        except (BotoCoreError, ValidationError):
            raise VaultUnavailable from None

    def read_action(self, organization_id: UUID, connection_id: UUID) -> ActionCredential:
        try:
            result = self.client.get_secret_value(
                SecretId=credential_name(self.namespace, organization_id, connection_id),
                VersionStage="AWSCURRENT",
            )
            secret = result.get("SecretString")
            if not isinstance(secret, str):
                raise VaultUnavailable
            return ActionCredential.model_validate_json(secret)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
                raise MissingCredential from None
            raise VaultUnavailable from None
        except (BotoCoreError, ValidationError):
            raise VaultUnavailable from None

    def retire(self, organization_id: UUID, connection_id: UUID) -> None:
        name = self._name(organization_id, connection_id)
        try:
            self.client.delete_secret(SecretId=name, RecoveryWindowInDays=7)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            if code == "InvalidRequestException" and self._retirement_started(name):
                return
            if code != "ResourceNotFoundException":
                raise VaultUnavailable from None
        except BotoCoreError:
            raise VaultUnavailable from None

    def _retirement_started(self, name: str) -> bool:
        try:
            return isinstance(
                self.client.describe_secret(SecretId=name).get("DeletedDate"), datetime
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
                return True
            raise VaultUnavailable from None
        except BotoCoreError:
            raise VaultUnavailable from None


@lru_cache(maxsize=8)
def aws_vault(region: str, namespace: str, kms_key_arn: str) -> CredentialVault:
    try:
        client = boto3.session.Session().client(
            "secretsmanager",
            region_name=region,
            config=Config(
                connect_timeout=2,
                read_timeout=3,
                retries={"mode": "standard", "total_max_attempts": 2},
                ignore_configured_endpoint_urls=True,
            ),
        )
    except (BotoCoreError, ClientError):
        raise VaultUnavailable from None
    return CredentialVault(namespace, kms_key_arn, cast(SecretsManager, client))
