from app.common.utils import utc_now
from datetime import datetime
from uuid import UUID
from sqlalchemy import delete, func, literal, or_, select
from sqlalchemy.orm import Session
from app.modules.sites.models import Site
from app.modules.configuration.models import (
    DropdownOption,
    TicketStatus,
    TicketStatusCategory,
    TicketStatusTransition,
    TicketTransitionRole,
    SiteManufacturer,
    ManufacturerModel,
)
from app.modules.configuration.models import ThermalCameraProfile
class TicketWorkflowRepository:
    # =========================================================
    # CATEGORY
    # =========================================================
    @staticmethod
    def create_category(
        db: Session,
        category: TicketStatusCategory,
    ) -> TicketStatusCategory:
        db.add(category)
        db.flush()
        return category

    @staticmethod
    def get_category(
        db: Session,
        category_id: UUID,
    ) -> TicketStatusCategory | None:
        return db.scalar(
            select(TicketStatusCategory).where(
                TicketStatusCategory.id == category_id
            )
        )

    @staticmethod
    def get_category_by_name(
        db: Session,
        name: str,
    ) -> TicketStatusCategory | None:
        return db.scalar(
            select(TicketStatusCategory).where(
                TicketStatusCategory.name == name
            )
        )

    @staticmethod
    def get_all_categories(
        db: Session,
    ) -> list[TicketStatusCategory]:
        return list(
            db.scalars(
                select(TicketStatusCategory)
                .where(TicketStatusCategory.is_active.is_(True))
                .order_by(
                    TicketStatusCategory.sort_order.asc(),
                    TicketStatusCategory.created_at.asc(),
                )
            ).all()
        )

    @staticmethod
    def get_next_category_sort_order(
        db: Session,
    ) -> int:
        max_val = db.scalar(
            select(func.max(TicketStatusCategory.sort_order))
        )
        return 1 if max_val is None else max_val + 1

    @staticmethod
    def update_category(
        db: Session,
        category: TicketStatusCategory,
    ) -> TicketStatusCategory:
        db.flush()
        return category


    @staticmethod
    def delete_category(
        db: Session,
        category: TicketStatusCategory,
    ) -> None:
        db.delete(category)
        db.flush()

    # =========================================================
    # STATUS
    # =========================================================

    @staticmethod
    def create_status(
        db: Session,
        status: TicketStatus,
    ) -> TicketStatus:
        db.add(status)
        db.flush()
        return status

    @staticmethod
    def get_status(
        db: Session,
        status_id: UUID,
    ) -> TicketStatus | None:
        return db.scalar(
            select(TicketStatus).where(
                TicketStatus.id == status_id,
                TicketStatus.is_active.is_(True),
            )
        )

    @staticmethod
    def get_status_by_name(
        db: Session,
        name: str,
    ) -> TicketStatus | None:
        return db.scalar(
            select(TicketStatus).where(
                TicketStatus.name == name
            )
        )

    @staticmethod
    def get_next_status_sort_order(
        db: Session,
    ) -> int:
        max_val = db.scalar(
            select(func.max(TicketStatus.sort_order))
        )
        return 1 if max_val is None else max_val + 1

    @staticmethod
    def get_all_statuses(
        db: Session,
    ) -> list[TicketStatus]:
        return list(
            db.scalars(
                select(TicketStatus)
                .where(TicketStatus.is_active.is_(True))
                .order_by(
                    TicketStatus.sort_order.asc(),
                    TicketStatus.created_at.asc(),
                )
            ).all()
        )

    @staticmethod
    def update_status(
        db: Session,
        status: TicketStatus,
    ) -> TicketStatus:
        db.flush()
        return status

    @staticmethod
    def delete_status(
        db: Session,
        status: TicketStatus,
    ) -> None:
        db.delete(status)
        db.flush()

    # =========================================================
    # TRANSITIONS
    # =========================================================

    @staticmethod
    def get_transition(
        db: Session,
        from_status_id: UUID,
        to_status_id: UUID,
    ) -> TicketStatusTransition | None:
        return db.scalar(
            select(TicketStatusTransition).where(
                TicketStatusTransition.from_status_id == from_status_id,
                TicketStatusTransition.to_status_id == to_status_id,
            )
        )

    @staticmethod
    def get_transition_by_id(
        db: Session,
        transition_id: UUID,
    ) -> TicketStatusTransition | None:
        return db.scalar(
            select(TicketStatusTransition).where(
                TicketStatusTransition.id == transition_id
            )
        )

    @staticmethod
    def get_transitions_from_status(
        db: Session,
        status_id: UUID,
    ) -> list[TicketStatusTransition]:
        return list(
            db.scalars(
                select(TicketStatusTransition).where(
                    TicketStatusTransition.from_status_id == status_id
                )
            ).all()
        )

    @staticmethod
    def create_transition(
        db: Session,
        transition: TicketStatusTransition,
    ) -> TicketStatusTransition:
        db.add(transition)
        db.flush()
        return transition

    @staticmethod
    def delete_transition(
        db: Session,
        transition: TicketStatusTransition,
    ) -> None:
        db.delete(transition)
        db.flush()

    @staticmethod
    def delete_transitions_from_status(
        db: Session,
        status_id: UUID,
    ) -> None:
        db.execute(
            delete(TicketStatusTransition).where(
                TicketStatusTransition.from_status_id == status_id
            )
        )
        db.flush()

    # =========================================================
    # TRANSITION ROLES
    # =========================================================

    @staticmethod
    def get_transition_roles(
        db: Session,
        transition_id: UUID,
    ) -> list[TicketTransitionRole]:
        return list(
            db.scalars(
                select(TicketTransitionRole).where(
                    TicketTransitionRole.transition_id == transition_id
                )
            ).all()
        )

    @staticmethod
    def get_transition_role(
        db: Session,
        transition_id: UUID,
        role_id: UUID,
    ) -> TicketTransitionRole | None:
        return db.scalar(
            select(TicketTransitionRole).where(
                TicketTransitionRole.transition_id == transition_id,
                TicketTransitionRole.role_id == role_id,
            )
        )

    @staticmethod
    def create_transition_role(
        db: Session,
        transition_role: TicketTransitionRole,
    ) -> TicketTransitionRole:
        db.add(transition_role)
        db.flush()
        return transition_role

    @staticmethod
    def delete_transition_role(
        db: Session,
        transition_role: TicketTransitionRole,
    ) -> None:
        db.delete(transition_role)
        db.flush()


    @staticmethod
    def delete_transition_roles(
        db: Session,
        transition_id: UUID,
    ) -> None:
        db.execute(
            delete(TicketTransitionRole).where(
                TicketTransitionRole.transition_id == transition_id
            )
        )
        db.flush()

    # =========================================================
    # DROPDOWN OPTIONS
    # =========================================================

    @staticmethod
    def create_dropdown_option(
        db: Session,
        option: DropdownOption,
    ) -> DropdownOption:
        db.add(option)
        db.flush()
        return option

    @staticmethod
    def get_dropdown_option(
        db: Session,
        option_id: UUID,
    ) -> DropdownOption | None:
        return db.scalar(
            select(DropdownOption).where(
                DropdownOption.id == option_id
            )
        )

    @staticmethod
    def get_dropdown_option_by_value(
        db: Session,
        dropdown_key: str,
        value: str,
    ) -> DropdownOption | None:
        return db.scalar(
            select(DropdownOption).where(
                DropdownOption.dropdown_key == dropdown_key,
                DropdownOption.value == value,
            )
        )

    @staticmethod
    def get_dropdown_option_by_sort_order(
        db: Session,
        dropdown_key: str,
        sort_order: int,
    ) -> DropdownOption | None:

        statement = select(
            DropdownOption
        ).where(
            DropdownOption.dropdown_key == dropdown_key,
            DropdownOption.sort_order == sort_order,
            DropdownOption.is_active.is_(True),
        )

        return db.scalar(statement)

    @staticmethod
    def get_dropdown_options(
        db: Session,
        dropdown_key: str,
        search: str | None = None,
    ) -> list[DropdownOption]:
        statement = select(DropdownOption).where(
            DropdownOption.dropdown_key == dropdown_key,
            DropdownOption.is_active.is_(True),
        )

        if search and search.strip():
            search_pattern = f"%{search.strip()}%"
            statement = statement.where(
                or_(
                    DropdownOption.value.ilike(search_pattern),
                    DropdownOption.description.ilike(search_pattern),
                )
            )

        statement = statement.order_by(
            DropdownOption.sort_order.asc(),
            DropdownOption.created_at.asc(),
        )

        return list(db.scalars(statement).all())

    @staticmethod
    def get_next_dropdown_sort_order(
        db: Session,
        dropdown_key: str,
    ) -> int:
        max_sort_order = db.scalar(
            select(func.max(DropdownOption.sort_order)).where(
                DropdownOption.dropdown_key == dropdown_key
            )
        )
        return 1 if max_sort_order is None else max_sort_order + 1

    @staticmethod
    def update_dropdown_option(
        db: Session,
        option: DropdownOption,
    ) -> DropdownOption:
        db.flush()
        return option

    @staticmethod
    def deactivate_dropdown_option(
        db: Session,
        option: DropdownOption,
    ) -> None:
        option.is_active = False
        db.flush()


    # =========================================================
    # SITE MANUFACTURER
    # =========================================================

    @staticmethod
    def get_manufacturers_by_site(
        db: Session,
        site_id: UUID,
        search: str | None = None,
    ) -> list[SiteManufacturer]:

        stmt = (
            select(SiteManufacturer)
            .where(
                SiteManufacturer.site_id == site_id,
                SiteManufacturer.is_active.is_(True),
            )
        )

        if search and search.strip():
            stmt = stmt.where(
                SiteManufacturer.name.ilike(f"%{search.strip()}%")
            )

        stmt = stmt.order_by(SiteManufacturer.name.asc())

        return list(db.scalars(stmt).all())

    @staticmethod
    def get_manufacturer_with_site_name(
        db: Session,
        manufacturer_id: UUID,
    ):
        stmt = (
            select(
                SiteManufacturer,
                Site.name.label("site_name"),
            )
            .join(
                Site,
                Site.id == SiteManufacturer.site_id,
            )
            .where(
                SiteManufacturer.id == manufacturer_id,
            )
        )

        return db.execute(stmt).first()


    @staticmethod
    def get_manufacturer(
        db: Session,
        manufacturer_id: UUID,
    ) -> SiteManufacturer | None:

        stmt = select(SiteManufacturer).where(
            SiteManufacturer.id == manufacturer_id
        )

        return db.scalar(stmt)


    @staticmethod
    def get_manufacturer_by_name(
        db: Session,
        site_id: UUID,
        name: str,
    ) -> SiteManufacturer | None:

        stmt = select(SiteManufacturer).where(
            SiteManufacturer.site_id == site_id,
            SiteManufacturer.name == name,
        )

        return db.scalar(stmt)


    @staticmethod
    def create_manufacturer(
        db: Session,
        manufacturer: SiteManufacturer,
    ) -> SiteManufacturer:
        db.add(manufacturer)
        db.flush()
        return manufacturer


    @staticmethod
    def update_manufacturer(
        db: Session,
        manufacturer: SiteManufacturer,
    ) -> SiteManufacturer:
        db.flush()
        return manufacturer

    @staticmethod
    def deactivate_manufacturer(
        db: Session,
        manufacturer: SiteManufacturer,
    ) -> None:
        manufacturer.is_active = False
        db.flush()



    # =========================================================
    # MANUFACTURER MODEL
    # =========================================================

    @staticmethod
    def get_models_by_manufacturer(
        db: Session,
        manufacturer_id: UUID,
        search: str | None = None,
    ) -> list[ManufacturerModel]:

        stmt = (
            select(ManufacturerModel)
            .where(
                ManufacturerModel.manufacturer_id == manufacturer_id,
                ManufacturerModel.is_active.is_(True),
            )
        )

        if search and search.strip():
            stmt = stmt.where(
                ManufacturerModel.name.ilike(f"%{search.strip()}%")
            )

        stmt = stmt.order_by(ManufacturerModel.name.asc())

        return list(db.scalars(stmt).all())

    @staticmethod
    def get_model_with_manufacturer_name(
        db: Session,
        model_id: UUID,
    ):
        stmt = (
            select(
                ManufacturerModel,
                SiteManufacturer.name.label(
                    "manufacturer_name"
                ),
            )
            .join(
                SiteManufacturer,
                SiteManufacturer.id
                == ManufacturerModel.manufacturer_id,
            )
            .where(
                ManufacturerModel.id == model_id,
            )
        )

        return db.execute(stmt).first()


    @staticmethod
    def get_model(
        db: Session,
        model_id: UUID,
    ) -> ManufacturerModel | None:

        stmt = select(ManufacturerModel).where(
            ManufacturerModel.id == model_id
        )

        return db.scalar(stmt)


    @staticmethod
    def get_model_by_name(
        db: Session,
        manufacturer_id: UUID,
        name: str,
    ) -> ManufacturerModel | None:

        stmt = select(ManufacturerModel).where(
            ManufacturerModel.manufacturer_id == manufacturer_id,
            ManufacturerModel.name == name,
        )

        return db.scalar(stmt)


    @staticmethod
    def create_model(
        db: Session,
        model: ManufacturerModel,
    ) -> ManufacturerModel:
        db.add(model)
        db.flush()
        return model


    @staticmethod
    def update_model(
        db: Session,
        model: ManufacturerModel,
    ) -> ManufacturerModel:
        db.flush()
        return model

    @staticmethod
    def deactivate_model(
        db: Session,
        model: ManufacturerModel,
    ) -> None:
        model.is_active = False
        db.flush()



class ThermalCameraProfileRepository:

    @staticmethod
    def get_by_id(db: Session, profile_id: UUID) -> ThermalCameraProfile | None:
        return db.get(ThermalCameraProfile, profile_id)

    @staticmethod
    def get_default_profile(db: Session) -> ThermalCameraProfile | None:
        stmt = select(ThermalCameraProfile).where(
            ThermalCameraProfile.is_default.is_(True)
        )
        return db.scalar(stmt)

    @staticmethod
    def set_default_profile(db: Session, profile_id: UUID) -> ThermalCameraProfile | None:
        # Acquire row-level locks on the target and current default to ensure atomic replacement
        profile = db.scalar(
            select(ThermalCameraProfile)
            .where(ThermalCameraProfile.id == profile_id)
            .with_for_update()
        )
        if not profile:
            return None

        # Unset any currently configured default
        current_defaults = list(
            db.scalars(
                select(ThermalCameraProfile)
                .where(ThermalCameraProfile.is_default.is_(True))
                .with_for_update()
            ).all()
        )
        for cur in current_defaults:
            if cur.id != profile.id:
                cur.is_default = False
                cur.updated_at = utc_now()

        profile.is_default = True
        profile.updated_at = utc_now()
        db.flush()
        return profile

    @staticmethod
    def clear_default_profile(db: Session) -> ThermalCameraProfile | None:
        current_defaults = list(
            db.scalars(
                select(ThermalCameraProfile)
                .where(ThermalCameraProfile.is_default.is_(True))
                .with_for_update()
            ).all()
        )
        cleared = None
        for cur in current_defaults:
            cur.is_default = False
            cur.updated_at = utc_now()
            cleared = cur
        db.flush()
        return cleared

    @staticmethod
    def list_profiles(
        db: Session,
        manufacturer: str | None = None,
        model: str | None = None,
        is_active: bool | None = True,
        is_approved: bool | None = None,
    ) -> list[ThermalCameraProfile]:
        stmt = select(ThermalCameraProfile)

        if is_active is not None:
            stmt = stmt.where(ThermalCameraProfile.is_active == is_active)

        if is_approved is not None:
            stmt = stmt.where(ThermalCameraProfile.is_approved == is_approved)

        if manufacturer:
            stmt = stmt.where(
                ThermalCameraProfile.manufacturer.ilike(f"%{manufacturer.strip()}%")
            )

        if model:
            stmt = stmt.where(
                ThermalCameraProfile.model.ilike(f"%{model.strip()}%")
            )

        stmt = stmt.order_by(
            ThermalCameraProfile.manufacturer,
            ThermalCameraProfile.model,
            ThermalCameraProfile.resolution_width,
        )

        return list(db.scalars(stmt).all())

    @staticmethod
    def get_duplicate(
        db: Session,
        manufacturer: str,
        model: str,
        width: int,
        height: int,
    ) -> ThermalCameraProfile | None:
        stmt = select(ThermalCameraProfile).where(
            ThermalCameraProfile.manufacturer == manufacturer,
            ThermalCameraProfile.model == model,
            ThermalCameraProfile.resolution_width == width,
            ThermalCameraProfile.resolution_height == height,
        )
        return db.scalar(stmt)

    @staticmethod
    def find_matching_approved_profile(
        db: Session,
        model: str,
        manufacturer: str | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> ThermalCameraProfile | None:
        stmt = select(ThermalCameraProfile).where(
            ThermalCameraProfile.is_active.is_(True),
            ThermalCameraProfile.is_approved.is_(True),
        )

        clean_model = model.strip().lower()
        # Direct exact or prefix model match
        stmt = stmt.where(
            func.lower(ThermalCameraProfile.model) == clean_model
        )

        if manufacturer:
            clean_mfg = manufacturer.strip().lower()
            stmt = stmt.where(
                func.lower(ThermalCameraProfile.manufacturer) == clean_mfg
            )

        if width and height:
            stmt = stmt.where(
                ThermalCameraProfile.resolution_width == width,
                ThermalCameraProfile.resolution_height == height,
            )

        match = db.scalar(stmt)
        if match:
            return match

        # Fallback: model substring match (respecting manufacturer filter if provided)
        fallback_stmt = select(ThermalCameraProfile).where(
            ThermalCameraProfile.is_active.is_(True),
            ThermalCameraProfile.is_approved.is_(True),
            or_(
                func.lower(ThermalCameraProfile.model).contains(clean_model),
                literal(clean_model).contains(func.lower(ThermalCameraProfile.model)),
            )
        )
        if manufacturer:
            clean_mfg = manufacturer.strip().lower()
            fallback_stmt = fallback_stmt.where(
                or_(
                    func.lower(ThermalCameraProfile.manufacturer) == clean_mfg,
                    func.lower(ThermalCameraProfile.manufacturer).contains(clean_mfg),
                    literal(clean_mfg).contains(func.lower(ThermalCameraProfile.manufacturer)),
                )
            )
        if width and height:
            fallback_stmt = fallback_stmt.where(
                ThermalCameraProfile.resolution_width == width,
                ThermalCameraProfile.resolution_height == height,
            )
        return db.scalar(fallback_stmt)

    @staticmethod
    def find_all_matching_approved_profiles(
        db: Session,
        model: str,
        manufacturer: str | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> list[ThermalCameraProfile]:
        clean_model = model.strip().lower()
        clean_mfg = manufacturer.strip().lower() if manufacturer else None

        stmt = select(ThermalCameraProfile).where(
            ThermalCameraProfile.is_active.is_(True),
            ThermalCameraProfile.is_approved.is_(True),
            func.lower(ThermalCameraProfile.model) == clean_model,
        )
        if clean_mfg:
            stmt = stmt.where(
                or_(
                    func.lower(ThermalCameraProfile.manufacturer) == clean_mfg,
                    func.lower(ThermalCameraProfile.manufacturer).contains(clean_mfg),
                    literal(clean_mfg).contains(func.lower(ThermalCameraProfile.manufacturer)),
                )
            )
        if width and height:
            stmt = stmt.where(
                ThermalCameraProfile.resolution_width == width,
                ThermalCameraProfile.resolution_height == height,
            )

        exact_matches = list(db.scalars(stmt).all())
        if exact_matches:
            return exact_matches

        fallback_stmt = select(ThermalCameraProfile).where(
            ThermalCameraProfile.is_active.is_(True),
            ThermalCameraProfile.is_approved.is_(True),
            or_(
                func.lower(ThermalCameraProfile.model).contains(clean_model),
                literal(clean_model).contains(func.lower(ThermalCameraProfile.model)),
            ),
        )
        if clean_mfg:
            fallback_stmt = fallback_stmt.where(
                or_(
                    func.lower(ThermalCameraProfile.manufacturer) == clean_mfg,
                    func.lower(ThermalCameraProfile.manufacturer).contains(clean_mfg),
                    literal(clean_mfg).contains(func.lower(ThermalCameraProfile.manufacturer)),
                )
            )
        if width and height:
            fallback_stmt = fallback_stmt.where(
                ThermalCameraProfile.resolution_width == width,
                ThermalCameraProfile.resolution_height == height,
            )

        return list(db.scalars(fallback_stmt).all())

    @staticmethod
    def create(db: Session, profile: ThermalCameraProfile) -> ThermalCameraProfile:
        db.add(profile)
        db.flush()
        return profile

    @staticmethod
    def update(db: Session, profile: ThermalCameraProfile) -> ThermalCameraProfile:
        db.flush()
        return profile

    @staticmethod
    def update_status(
        db: Session,
        profile: ThermalCameraProfile,
        is_active: bool,
    ) -> ThermalCameraProfile:
        profile.is_active = is_active
        profile.updated_at = utc_now()
        db.flush()
        return profile

    @staticmethod
    def update_approval(
        db: Session,
        profile: ThermalCameraProfile,
        is_approved: bool,
    ) -> ThermalCameraProfile:
        profile.is_approved = is_approved
        profile.updated_at = utc_now()
        db.flush()
        return profile
