"""Administrator-only: how each Bedrock API key is doing, and renewing it. Never a key."""

from typing import Annotated, cast

from fastapi import APIRouter, Query, Request

from mosaic_api.api import Admin, _actor
from mosaic_api.bedrock_key_lifecycle import (
    AwsRoleSetup,
    BedrockKeyView,
    RenewalTurnOn,
    RenewedKeyView,
)
from mosaic_api.services.bedrock_keys import BedrockKeyService

bedrock_keys_router = APIRouter(prefix="/api/v1/bedrock-keys", tags=["admin"])


def _service(request: Request) -> BedrockKeyService:
    return cast(BedrockKeyService, request.app.state.bedrock_key_service)


@bedrock_keys_router.get("")
async def list_bedrock_keys(request: Request, auth: Admin) -> list[BedrockKeyView]:
    return await _service(request).list_keys(_actor(auth))


@bedrock_keys_router.post("/{endpoint_id}/look")
async def look_at_bedrock_key(request: Request, auth: Admin, endpoint_id: str) -> BedrockKeyView:
    return await _service(request).look(_actor(auth), endpoint_id)


@bedrock_keys_router.post("/{endpoint_id}/refresh")
async def refresh_bedrock_key(request: Request, auth: Admin, endpoint_id: str) -> BedrockKeyView:
    return await _service(request).refresh(_actor(auth), endpoint_id)


@bedrock_keys_router.post("/{endpoint_id}/check")
async def check_bedrock_key(request: Request, auth: Admin, endpoint_id: str) -> BedrockKeyView:
    return await _service(request).check_key(_actor(auth), endpoint_id)


@bedrock_keys_router.post("/{endpoint_id}/renew")
async def renew_bedrock_key(request: Request, auth: Admin, endpoint_id: str) -> RenewedKeyView:
    return await _service(request).renew_now(_actor(auth), endpoint_id)


@bedrock_keys_router.get("/{endpoint_id}/role-setup")
async def bedrock_key_role_setup(
    request: Request,
    auth: Admin,
    endpoint_id: str,
    role_arn: Annotated[str | None, Query(alias="roleArn", max_length=2048)] = None,
) -> AwsRoleSetup:
    return await _service(request).role_setup(_actor(auth), endpoint_id, role_arn)


@bedrock_keys_router.put("/{endpoint_id}/renewal")
async def turn_on_bedrock_key_renewal(
    request: Request, auth: Admin, endpoint_id: str, payload: RenewalTurnOn
) -> BedrockKeyView:
    return await _service(request).turn_on(_actor(auth), endpoint_id, payload.role_arn)


@bedrock_keys_router.delete("/{endpoint_id}/renewal")
async def turn_off_bedrock_key_renewal(
    request: Request, auth: Admin, endpoint_id: str
) -> BedrockKeyView:
    return await _service(request).turn_off(_actor(auth), endpoint_id)
