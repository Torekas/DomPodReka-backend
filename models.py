from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Key = Annotated[str, Field(pattern=r"^[a-f0-9-]{36}$")]
Title = Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")]
Short = Annotated[str, Field(max_length=100)]
Money = Annotated[int, Field(gt=0, le=9999999999)]


class Form(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Bill(Form):
    id: Key
    title: Title
    category: Short = ""
    cents: Money | None = None
    first: date
    unit: int = Field(ge=0, le=4)
    step: int = Field(ge=1, le=365)
    until: date | Literal[""] = ""
    notes: str = Field(default="", max_length=1000)
    responsible: Short = ""

    @model_validator(mode="after")
    def valid_dates(self):
        if self.until and self.until < self.first:
            raise ValueError("invalid end")
        return self


class Change(Form):
    id: str = Field(pattern=r"^[a-f0-9-]{36}:\d{4}-\d{2}-\d{2}$")
    date: date
    cents: Money | None = None
    paid: date | Literal[""] = ""
    payer: Short = ""
    skipped: bool = False
    author: Short = ""

    @model_validator(mode="after")
    def valid_change(self):
        date.fromisoformat(self.id.split(":")[1])
        if self.paid and (not self.cents or self.skipped):
            raise ValueError("payment needs an amount")
        return self


class Shopping(Form):
    id: Key
    title: Title


class Product(Form):
    id: Key
    listId: Key
    name: Title
    quantity: Short = ""
    category: Short = ""
    who: Short = ""
    done: bool = False


class House(Form):
    bills: list[Bill] = Field(default_factory=list, max_length=300)
    changes: list[Change] = Field(default_factory=list, max_length=6000)
    lists: list[Shopping] = Field(default_factory=list, max_length=100)
    items: list[Product] = Field(default_factory=list, max_length=2000)

    @model_validator(mode="after")
    def relations(self):
        for rows in (self.bills, self.changes, self.lists, self.items):
            if len({r.id for r in rows}) != len(rows):
                raise ValueError("duplicate key")
        bills = {b.id for b in self.bills}
        lists = {s.id for s in self.lists}
        if any(c.id.split(":")[0] not in bills for c in self.changes):
            raise ValueError("missing bill")
        if any(p.listId not in lists for p in self.items):
            raise ValueError("missing list")
        return self


class Save(Form):
    homeId: Key
    revision: int = Field(ge=0)
    data: House


class Nick(Form):
    name: Annotated[str, Field(min_length=1, max_length=40, pattern=r"\S")]


class Join(Nick):
    code: str = Field(min_length=10, max_length=60)


class Device(Form):
    token: str = Field(min_length=20, max_length=512)
