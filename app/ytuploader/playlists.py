"""One playlist per thinker (Cortella, Clóvis de Barros...).

The person is found by name in the video's title and description. An existing playlist whose
title has one of the person's names is used; otherwise a new one is made from PLAYLIST_TITLE.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable

from .youtube import API, YouTube, YouTubeError, normalize_title

Log = Callable[[str], None]

# "Name|other name|..." : the first one is the playlist name, all of them are searched for.
DEFAULT_PEOPLE = [
    "Mario Sergio Cortella|Cortella",
    "Clóvis de Barros Filho|Clóvis de Barros|Clovis de Barros",
    "Leandro Karnal|Karnal",
    "Luiz Felipe Pondé|Pondé",
]


@dataclass
class Person:
    name: str
    aliases: list[str] = field(default_factory=list)

    @classmethod
    def parse(cls, text: str) -> "Person":
        names = [n.strip() for n in text.split("|") if n.strip()]
        return cls(names[0], names)

    def found_in(self, text: str) -> bool:
        wanted = f" {normalize_title(text)} "
        return any(f" {normalize_title(alias)} " in wanted for alias in self.aliases if normalize_title(alias))


def people_in(people: list[Person], title: str, description: str = "") -> list[Person]:
    return [p for p in people if p.found_in(f"{title}\n{description}")]


class Playlists:
    """Finds or makes each person's playlist (once per run) and adds videos to it."""

    def __init__(self, yt: YouTube, people: list[Person], title_template: str = "{person}",
                 privacy: str = "public", log: Log = print):
        self.yt = yt
        self.people = people
        self.template = title_template or "{person}"
        self.privacy = privacy
        self.log = log
        self._mine: list[dict] | None = None
        self._ids: dict[str, str] = {}
        self._contents: dict[str, set[str]] = {}

    def mine(self) -> list[dict]:
        """The channel's playlists: [{"id", "title"}]. 1 quota unit per 50."""
        if self._mine is None:
            self._mine, token = [], ""
            while True:
                params = {"part": "snippet", "mine": "true", "maxResults": 50}
                if token:
                    params["pageToken"] = token
                page = self.yt._api("playlists", **params)
                self._mine += [{"id": p["id"], "title": (p.get("snippet") or {}).get("title", "")}
                               for p in page.get("items") or []]
                token = page.get("nextPageToken") or ""
                if not token:
                    break
        return self._mine

    def playlist_for(self, person: Person, create: bool = True) -> str | None:
        if person.name in self._ids:
            return self._ids[person.name]
        for playlist in self.mine():
            if person.found_in(playlist["title"]):
                self._ids[person.name] = playlist["id"]
                return playlist["id"]
        if not create:
            return None
        title = self.template.format(person=person.name)[:150]
        response = self.yt.http.post(f"{API}/playlists", params={"part": "snippet,status"}, headers=self.yt._headers(),
                                     json={"snippet": {"title": title, "description": f"Cortes de {person.name}."},
                                           "status": {"privacyStatus": self.privacy}})
        if response.status_code != 200:
            raise self.yt._error(response)
        playlist_id = response.json()["id"]
        self.mine().append({"id": playlist_id, "title": title})
        self._ids[person.name] = playlist_id
        self._contents[playlist_id] = set()  # new and empty (listing it right away can answer 404)
        self.log(f"   New playlist '{title}'.")
        return playlist_id

    def contents(self, playlist_id: str) -> set[str]:
        if playlist_id not in self._contents:
            ids, token = set(), ""
            while True:
                params = {"part": "contentDetails", "playlistId": playlist_id, "maxResults": 50}
                if token:
                    params["pageToken"] = token
                page = self.yt._api("playlistItems", **params)
                ids |= {(i.get("contentDetails") or {}).get("videoId") for i in page.get("items") or []}
                token = page.get("nextPageToken") or ""
                if not token:
                    break
            self._contents[playlist_id] = ids
        return self._contents[playlist_id]

    def add(self, video_id: str, title: str, description: str = "") -> list[str]:
        """Adds the video to the playlist of each person it mentions. Returns the playlist titles."""
        added = []
        for person in people_in(self.people, title, description):
            try:
                playlist_id = self.playlist_for(person)
                if video_id in self.contents(playlist_id):
                    continue
                for wait in (0, 5, 15, 30):  # a playlist created seconds ago can still answer 404
                    time.sleep(wait)
                    response = self.yt.http.post(
                        f"{API}/playlistItems", params={"part": "snippet"}, headers=self.yt._headers(),
                        json={"snippet": {"playlistId": playlist_id,
                                          "resourceId": {"kind": "youtube#video", "videoId": video_id}}})
                    if response.status_code != 404:
                        break
                if response.status_code != 200:
                    raise self.yt._error(response)
                self._contents[playlist_id].add(video_id)
                added.append(next(p["title"] for p in self.mine() if p["id"] == playlist_id))
            except YouTubeError as error:
                self.log(f"   Playlist of {person.name}: {error}")
        return added


def parse_people(value: str) -> list[Person]:
    """PLAYLIST_PEOPLE in .env: entries separated by ";" (aliases inside an entry by "|")."""
    entries = [e for e in re.split(r"[;\n]", value) if e.strip()] if value.strip() else DEFAULT_PEOPLE
    return [Person.parse(e) for e in entries]
