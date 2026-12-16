from fastapi import Query, Request


def services(request: Request):
    svc = request.app.state.services
    svc.refresh()
    return svc


def page(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)) -> dict:
    return {"limit": limit, "offset": offset}
