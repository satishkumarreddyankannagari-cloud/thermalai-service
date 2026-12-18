from typing import Any
from sqlalchemy.orm import Session
from app.common.utils import normalize_name
from app.core.access import assigned_permissions, is_root_admin, can_manage_team
from app.modules.menu.config import MENU_CONFIG
from app.modules.users.models import User


class MenuService:

    @staticmethod
    def get_menu(
        db: Session,
        current_user: User,
    ) -> list[dict[str, Any]]:

        # Root admin bypasses endpoint checks everywhere, so they see all names.
        # Every other role sees only items whose API permissions they actually have.
        is_admin = is_root_admin(db, current_user)
        user_permissions = assigned_permissions(db=db, user=current_user)
        is_team_manager = can_manage_team(db, current_user)
        menu_items = []

        for group in sorted(
            MENU_CONFIG,
            key=lambda item: item.get("order", 0),
        ):
            visible_children = []

            for item in sorted(
                group.get("children", []),
                key=lambda child: child.get("order", 0),
            ):
                if "permissions" in item:
                    required_permissions = item["permissions"]
                elif "permission" in item:
                    required_permissions = [item["permission"]]
                else:
                    required_permissions = []

                if is_admin:
                    visible = True
                elif not required_permissions:
                    visible = False
                else:
                    visible = any(
                        normalize_name(permission) in user_permissions
                        for permission in required_permissions
                    )

                if not visible:
                    continue

                visible_children.append(
                    {
                        "key": item["key"],
                        "label": "My Team" if is_team_manager and item["key"] == "users" else item["label"],
                        "type": item.get("type", "item"),
                        "path": item.get("path"),
                        "icon": item.get("icon"),
                        "order": item.get("order", 0),
                        "children": [],
                    }
                )

            if visible_children:
                menu_items.append(
                    {
                        "key": group["key"],
                        "label": group["label"],
                        "type": group.get("type", "group"),
                        "order": group.get("order", 0),
                        "path": None,
                        "icon": None,
                        "children": visible_children,
                    }
                )

        return menu_items
