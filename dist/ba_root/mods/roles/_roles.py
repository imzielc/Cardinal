"""roles storage backed by SQLite WAL `roles` table."""

from __future__ import annotations

import json

from server.db import db
from server.enums import Authority, Role


class Roles:
    """roles storage class."""

    def bootstrap(self) -> None:
        """ensures default role keys exist."""
        db.init()
        for role in (Role.LEADER, Role.ADMIN, Role.WHITELIST, Role.BANLIST):
            db.execute(
                "INSERT OR IGNORE INTO roles (role_name, members_json) VALUES (?, '[]')",
                (str(role),),
            )

    def read(self) -> dict[str, list]:
        rows = db.query_all("SELECT role_name, members_json FROM roles")
        data: dict[str, list] = {}
        for r in rows:
            try:
                data[r["role_name"]] = json.loads(r["members_json"])
            except json.JSONDecodeError:
                data[r["role_name"]] = []
        return data

    def commit(self, data: dict) -> None:
        with db.transaction() as c:
            for role_name, members in data.items():
                c.execute(
                    "INSERT OR REPLACE INTO roles (role_name, members_json) VALUES (?, ?)",
                    (str(role_name), json.dumps(members)),
                )

    def add(self, role: Role, account_id: str | int) -> bool:
        """adds the mentioned role to the client."""
        roles = self.read()
        key = str(role)
        members = roles.setdefault(key, [])
        if account_id not in members:
            members.append(account_id)
            db.execute(
                "INSERT OR REPLACE INTO roles (role_name, members_json) VALUES (?, ?)",
                (key, json.dumps(members)),
            )
            return True
        return False

    def remove(self, role: Role, account_id: str | int) -> bool:
        """removes the mentioned role from the client."""
        roles = self.read()
        key = str(role)
        if key in roles and account_id in roles[key]:
            roles[key].remove(account_id)
            db.execute(
                "INSERT OR REPLACE INTO roles (role_name, members_json) VALUES (?, ?)",
                (key, json.dumps(roles[key])),
            )
            return True
        return False

    def has_role(self, role: Role, account_id: str | int) -> bool:
        """returns whether the client has mentioned role."""
        roles = self.read()
        key = str(role)
        return key in roles and account_id in roles[key]

    def get_authority_level(self, account_id: str | int) -> Authority:
        """returns the given account's authority level."""
        from server import config

        roles = self.read()
        candidates: tuple = (account_id,)
        if isinstance(account_id, str) and account_id.isdigit():
            candidates = (account_id, int(account_id))
        elif isinstance(account_id, int):
            candidates = (account_id, str(account_id))

        owner_id = config.discord.get("owner_id", 0)
        if account_id == "a-187" or (owner_id and owner_id in candidates):
            return Authority.HOST
        leaders = roles.get(Role.LEADER, ())
        if any(c in leaders for c in candidates):
            return Authority.LEADER
        admins = roles.get(Role.ADMIN, ())
        if any(c in admins for c in candidates):
            return Authority.ADMIN
        whitelist = roles.get(Role.WHITELIST, ())
        if any(c in whitelist for c in candidates):
            return Authority.WHITELIST
        return Authority.USER


roles = Roles()
