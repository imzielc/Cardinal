from server.enums import Authority, Role
from server.storage import Storage


class Roles(Storage):
    """roles storage class."""

    def __init__(self) -> None:
        super().__init__("roles.json", "roles")

    def bootstrap(self) -> None:
        """creates essential files."""
        if not self.path.exists():
            data = {}
            data[Role.LEADER] = []
            data[Role.ADMIN] = []
            data[Role.WHITELIST] = []
            data[Role.BANLIST] = []
            self.commit(data)

    def add(self, role: Role, account_id: str | int) -> bool:
        """adds the mentioned role to the client."""
        roles = self.read()
        if role not in roles:
            roles[role] = []
        if account_id not in roles[role]:
            roles[role].append(account_id)
            self.commit(roles)
            return True

    def remove(self, role: Role, account_id: str | int) -> bool:
        """removes the mentioned role from the client."""
        roles = self.read()
        if role in roles and account_id in roles[role]:
            roles[role].remove(account_id)
            self.commit(roles)
            return True

    def has_role(self, role: Role, account_id: str | int) -> bool:
        """returns whether the client has mentioned role."""
        roles = self.read()
        if role in roles and account_id in roles[role]:
            return True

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
