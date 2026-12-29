from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

Status = Literal["firing", "resolved"]


class NotificationAlert(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)

    status: Status
    labels: dict[str, str]
    annotations: dict[str, str] = Field(default_factory=dict)
    startsAt: AwareDatetime
    endsAt: AwareDatetime
    fingerprint: str = Field(pattern="^[a-f0-9]{16}$")

    @model_validator(mode="after")
    def validate_alert(self) -> "NotificationAlert":
        if not self.labels.get("alertname", "").strip():
            raise ValueError("Missing alert name")
        if self.status == "resolved" and self.endsAt < self.startsAt:
            raise ValueError("Invalid resolution time")
        return self


class Notification(BaseModel):
    version: Literal["4"]
    status: Status
    alerts: list[NotificationAlert] = Field(min_length=1, max_length=100)
    truncatedAlerts: Literal[0] = 0

    @model_validator(mode="after")
    def validate_group(self) -> "Notification":
        firing = any(item.status == "firing" for item in self.alerts)
        if firing != (self.status == "firing"):
            raise ValueError("Inconsistent group status")
        return self
