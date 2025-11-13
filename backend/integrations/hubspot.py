# slack.py

import json
import secrets
import asyncio
import base64
import requests
import httpx
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse


from integrations.integration_item import integrationItem
from redis_client import add_key_value_redis, get_value_redis, delete_key_redis


CLIENT_ID = "YOUR_HUBSPOT_CLIENT_ID"
CLIENT_SECRET = "YOUR_HUBSPOT_CLIENT_SECRET"
REDIRECT_URI = "http://localhost:8000/integrations/hubspot/oauth2callback"


encoded_client_id_secret = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()

authorization_url = (
    f"https://app.hubspot.com/oauth/authorize?"
    f"client_id={CLIENT_ID}"
    f"&redirect_uri={REDIRECT_URI}"
    f"&scope=crm.objects.contacts.read%20crm.objects.owners.read"
    f"&response_type=code"
)

async def authorize_hubspot(user_id, org_id):
     """Redirect user to HubSpot OAuth consent screen."""
    state_data = {
        "state": secrets.token_urlsafe(32),
        "user_id": user_id,
        "org_id": org_id
    }
    encoded_state = json.dumps(state_data)
    await add_key_value_redis(f"hubspot_state:{org_id}:{user_id}", encoded_state, expire=600)

    return f"{authorization_url}&state={encoded_state}"


async def oauth2callback_hubspot(request: Request):
     """Handle OAuth2 callback, verify state, exchange code for access token."""
    if request.query_params.get("error"):
        raise HTTPException(status_code=400, detail=request.query_params.get("error"))

    code = request.query_params.get("code")
    encoded_state = request.query_params.get("state")
    state_data = json.loads(encoded_state)

    original_state = state_data.get("state")
    user_id = state_data.get("user_id")
    org_id = state_data.get("org_id")

    saved_state = await get_value_redis(f"hubspot_state:{org_id}:{user_id}")

    if not saved_state or original_state != json.loads(saved_state).get("state"):
        raise HTTPException(status_code=400, detail="State does not match.")

    async with httpx.AsyncClient() as client:
        response, _ = await asyncio.gather(
            client.post(
                "https://api.hubapi.com/oauth/v1/token",
                data={
                    "grant_type": "authorization_code",
                    "client_id": CLIENT_ID,
                    "client_secret": CLIENT_SECRET,
                    "redirect_uri": REDIRECT_URI,
                    "code": code,
                },
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                }
            ),
            delete_key_redis(f"hubspot_state:{org_id}:{user_id}")
        )

    if response.status_code != 200:
        raise HTTPException(status_code=response.status_code, detail=response.text)

    await add_key_value_redis(
        f"hubspot_credentials:{org_id}:{user_id}",
        json.dumps(response.json()),
        expire=600
    )

    close_window_script = """
    <html><script>window.close();</script></html>
    """
    return HTMLResponse(content=close_window_script)

async def get_hubspot_credentials(user_id, org_id):
     """Fetch stored credentials from Redis."""
    credentials = await get_value_redis(f"hubspot_credentials:{org_id}:{user_id}")
    if not credentials:
        raise HTTPException(status_code=400, detail="No credentials found.")
    credentials = json.loads(credentials)
    await delete_key_redis(f"hubspot_credentials:{org_id}:{user_id}")
    return credentials

async def create_integration_item_metadata_object(response_json):
    """Create IntegrationItem metadata from HubSpot object."""
    integration_item_metadata = IntegrationItem(
        id=response_json.get("id"),
        type=response_json.get("type", "contact"),
        name=response_json.get("properties", {}).get("firstname", "HubSpot Object"),
        creation_time=response_json.get("createdAt"),
        last_modified_time=response_json.get("updatedAt"),
        parent_id=None,
    )
    return integration_item_metadata

async def get_items_hubspot(credentials):
    """Get contacts (or other CRM items) from HubSpot."""
    access_token = credentials.get("access_token")
    response = requests.get(
        "https://api.hubapi.com/crm/v3/objects/contacts",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }
    )

    if response.status_code != 200:
        raise HTTPException(status_code=response.status_code, detail=response.text)

    results = response.json().get("results", [])
    list_of_integration_item_metadata = []
    for result in results:
        item = await create_integration_item_metadata_object(result)
        list_of_integration_item_metadata.append(item)

    return list_of_integration_item_metadata