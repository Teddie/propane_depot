"""Sensor platform for Propane Depot integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, PERCENTAGE, UnitOfVolume
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import PropaneDepotConfigEntry
from .api import TankData
from .const import DOMAIN
from .coordinator import PropaneDepotCoordinator


@dataclass(frozen=True, kw_only=True)
class PropaneDepotSensorEntityDescription(SensorEntityDescription):
    """Describes a Propane Depot sensor entity."""

    value_fn: Callable[[TankData], StateType | date | None]


SENSOR_DESCRIPTIONS: tuple[PropaneDepotSensorEntityDescription, ...] = (
    PropaneDepotSensorEntityDescription(
        key="fill_level",
        translation_key="fill_level",
        native_unit_of_measurement=UnitOfVolume.GALLONS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        icon="mdi:propane-tank",
        value_fn=lambda data: data.current_gallons,
    ),
    PropaneDepotSensorEntityDescription(
        key="tank_capacity",
        translation_key="tank_capacity",
        native_unit_of_measurement=UnitOfVolume.GALLONS,
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:propane-tank-outline",
        value_fn=lambda data: data.capacity_gallons,
    ),
    PropaneDepotSensorEntityDescription(
        key="fill_percentage",
        translation_key="fill_percentage",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        icon="mdi:propane-tank",
        value_fn=lambda data: data.fill_percentage,
    ),
    PropaneDepotSensorEntityDescription(
        key="price_per_gallon",
        translation_key="price_per_gallon",
        native_unit_of_measurement="$/gal",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:currency-usd",
        value_fn=lambda data: data.price_per_gallon,
    ),
    PropaneDepotSensorEntityDescription(
        key="last_delivery_date",
        translation_key="last_delivery_date",
        device_class=SensorDeviceClass.DATE,
        value_fn=lambda data: data.last_delivery_date,
    ),
    PropaneDepotSensorEntityDescription(
        key="last_delivery_amount",
        translation_key="last_delivery_amount",
        native_unit_of_measurement=UnitOfVolume.GALLONS,
        suggested_display_precision=1,
        icon="mdi:truck-delivery",
        value_fn=lambda data: data.last_delivery_gallons,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: PropaneDepotConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Propane Depot sensors from a config entry."""
    coordinator = config_entry.runtime_data

    seen: set[str] = set()

    @callback
    def discover_tanks() -> None:
        """Add sensors once per tank, including tanks first seen on later polls."""
        if not coordinator.last_update_success:
            return
        entities = []
        for tank_id, tank in coordinator.data.items():
            if tank_id in seen:
                continue
            seen.add(tank_id)
            entities.extend(
                PropaneDepotSensor(coordinator, tank_id, tank.name, description)
                for description in SENSOR_DESCRIPTIONS
            )
        if entities:
            async_add_entities(entities)

    discover_tanks()
    config_entry.async_on_unload(coordinator.async_add_listener(discover_tanks))


class PropaneDepotSensor(
    CoordinatorEntity[PropaneDepotCoordinator], SensorEntity
):
    """A Propane Depot sensor entity."""

    entity_description: PropaneDepotSensorEntityDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: PropaneDepotCoordinator,
        tank_id: str,
        tank_name: str | None,
        description: PropaneDepotSensorEntityDescription,
    ) -> None:
        """Initialize sensor entity."""
        super().__init__(coordinator)
        self.entity_description = description
        self._tank_id = tank_id
        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}_{tank_id}_{description.key}"
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, tank_id)},
            name=tank_name or f"Propane Tank {tank_id}",
            manufacturer="Propane Depot",
            model="Monitored Tank",
        )

    @property
    def native_value(self) -> StateType | date | None:
        """Return the sensor value."""
        tank_data = self.coordinator.data.get(self._tank_id)
        if tank_data is None:
            return None
        return self.entity_description.value_fn(tank_data)

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        return super().available and self._tank_id in self.coordinator.data
