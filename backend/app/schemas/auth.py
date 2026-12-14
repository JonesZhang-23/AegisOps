from typing import Annotated
from unicodedata import category

from pydantic import AfterValidator, BaseModel, Field

PASSWORD_MIN_LENGTH = 10
PASSWORD_MAX_LENGTH = 30
PASSWORD_REQUIREMENT = "密码须为 10–30 个字符，至少包含字母、数字、特殊符号中的两类"


def validate_password(password: str) -> str:
    kinds = (
        any(character.isalpha() for character in password),
        any(character.isdecimal() for character in password),
        any(category(character)[0] in "PS" for character in password),
    )
    if not PASSWORD_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH or sum(kinds) < 2:
        raise ValueError(PASSWORD_REQUIREMENT)
    return password


NewPassword = Annotated[
    str, Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH),
    AfterValidator(validate_password),
]


class RegisterRequest(BaseModel):
    username: str = Field(
        min_length=3,
        max_length=50
    )

    password: NewPassword


class LoginRequest(BaseModel):
    username: str
    password: str


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=50)
    new_password: NewPassword

class TokenResponse(BaseModel):
    access_token: str
    token_type: str
    user_id: int
    username: str
    role: str
