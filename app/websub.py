"""WebSub helpers: topic and callback URLs (T2.2).

The topic URL is built only here, so subscribing (T2.4) and the GET /websub
check compare the exact same string. It uses YouTube's push form with
``/xml/feeds/`` (not the RSS ``/feeds/`` URL).

Subscribe / renew requests come in T2.4 and T2.5.
"""

from __future__ import annotations

HUB_URL = "https://pubsubhubbub.appspot.com/subscribe"
TOPIC_URL = "https://www.youtube.com/xml/feeds/videos.xml?channel_id={channel_id}"
CALLBACK_PATH = "/websub"


def topic_url(channel_id: str) -> str:
    return TOPIC_URL.format(channel_id=channel_id)


def callback_url(public_base_url: str) -> str:
    return public_base_url.rstrip("/") + CALLBACK_PATH
