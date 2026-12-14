from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.database import get_db
from app.core.redis_client import redis_client
from app.schemas.auth import ChangePasswordRequest, RegisterRequest, LoginRequest, TokenResponse
from app.services.auth_service import register_user, login_user, password_hash, replace_password

from app.dependencies import get_current_user, require_admin, security
from app.models.user import User

class AuthRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def redact_invalid_input(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as error:
                detail = [{key: detail[key] for key in ("loc", "msg", "type")} for detail in error.errors()]
                raise HTTPException(status_code=422, detail=detail) from None

        return redact_invalid_input


router = APIRouter(
    prefix="/api/auth",
    tags=["认证"],
    route_class=AuthRoute,
)


# =========================
# 用户注册
# =========================

@router.post("/register")
def register(
    request: RegisterRequest,
    db: Session = Depends(get_db)
):
    user = register_user(
        db=db,
        username=request.username,
        password=request.password
    )

    if user is None:
        raise HTTPException(
            status_code=400,
            detail="用户名已存在"
        )

    return {
        "message": "注册成功",
        "user_id": user.id,
        "username": user.username
    }


# =========================
# 用户登录
# =========================

@router.post(
    "/login",
    response_model=TokenResponse
)
def login(
    request: LoginRequest,
    db: Session = Depends(get_db)
):
    result = login_user(
        db=db,
        username=request.username,
        password=request.password
    )

    # 用户不存在或者密码错误
    if result is None:
        raise HTTPException(
            status_code=401,
            detail="用户名或密码错误"
        )

    return result

@router.get("/me")
def get_me(
    current_user: User = Depends(get_current_user)
):
    return {
        "user_id": current_user.id,
        "username": current_user.username,
        "role": current_user.role
    }


@router.post("/logout", status_code=204)
def logout(credentials: HTTPAuthorizationCredentials = Depends(security)) -> Response:
    redis_client.delete(f"login:token:{credentials.credentials}")
    return Response(status_code=204)


@router.post("/change-password", status_code=204)
def change_password(
    request: ChangePasswordRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    if not password_hash.verify(request.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="当前密码不正确")
    if request.current_password == request.new_password:
        raise HTTPException(status_code=400, detail="新密码需与当前密码不同")
    if not replace_password(db, user, request.new_password):
        raise HTTPException(status_code=409, detail="密码已发生变化，请重新登录")
    return Response(status_code=204)

@router.get("/admin/test")
def admin_test(
    current_user: User = Depends(require_admin)
):
    return {
        "message": "管理员权限验证成功",
        "user_id": current_user.id,
        "username": current_user.username,
        "role": current_user.role
    }
