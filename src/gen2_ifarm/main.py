"""gen2-ifarm API: the iFarm farmer API on the Gen2 Farmer Registry (no update endpoint)."""
import asyncio
import contextlib
import logging
from typing import Union

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .auth import require_ifarm_token
from .config import get_settings
from .ledger import Ledger
from .registry.master_data import MasterData, MasterDataUnavailable
from .registry.partner_api import PartnerApi, RegistryUnavailable
from .schemas import CheckResponse, CreateRequest, CreateResponse, PullRequest, PullResponse, SubmissionStatus
from .service import BadRequest, Conflict, IFarmService, NotFound

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
_logger = logging.getLogger("gen2_ifarm")


def build_service() -> IFarmService:
    settings = get_settings()
    return IFarmService(settings, PartnerApi(settings), MasterData(settings), Ledger(settings.database_url))


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    service = getattr(app.state, "service", None) or build_service()
    app.state.service = service
    await service.ledger.create_schema()

    async def loop():
        while True:
            await asyncio.sleep(service.settings.retry_interval_seconds)
            try:
                await service.background_pass()
            except Exception:  # keep retrying; one bad pass mustn't stop the loop
                _logger.exception("Background pass failed")

    task = asyncio.create_task(loop())
    yield
    task.cancel()


app = FastAPI(title="gen2-ifarm", version="0.1.0", lifespan=lifespan,
              description="iFarm farmer API on the OpenG2P Gen2 Farmer Registry, through its Partner API.")


def svc(request: Request) -> IFarmService:
    return request.app.state.service


def _errors(detail: str, code: str) -> dict:
    return {"errors": [{"code": code, "message": detail}]}


@app.exception_handler(HTTPException)
async def http_error(_, exc: HTTPException):
    return JSONResponse(_errors(str(exc.detail), f"IFARM-{exc.status_code}"), status_code=exc.status_code,
                        headers=getattr(exc, "headers", None))


@app.exception_handler(RequestValidationError)
async def validation_error(_, exc: RequestValidationError):
    messages = []
    for e in exc.errors():
        where = ".".join(str(p) for p in e.get("loc", [])[1:])
        messages.append(f"{where}: {e.get('msg')}" if where else e.get("msg"))
    return JSONResponse({"errors": [{"code": "IFARM-400", "message": m} for m in messages]}, status_code=400)


async def _call(coro):
    try:
        return await coro
    except BadRequest as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))
    except NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    except Conflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc))
    except (RegistryUnavailable, MasterDataUnavailable) as exc:
        _logger.error("Registry unavailable: %s", exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Farmer Registry unavailable: {exc}")


@app.get("/ping", include_in_schema=False)
async def ping():
    return {"status": "ok"}


@app.post("/farmer/create", response_model=Union[CreateResponse, CheckResponse],
          status_code=status.HTTP_202_ACCEPTED, tags=["farmer"],
          responses={200: {"model": CheckResponse, "description": "check_only: whether the farmer exists"},
                     202: {"model": CreateResponse, "description": "Sent to the registry as an intake"},
                     409: {"description": "The farmer already exists (registered, or sent and pending)"}},
          summary="Register a farmer in the Farmer Registry (intake), or check whether one exists")
async def create(req: CreateRequest, response: Response, request: Request, token: dict = Depends(require_ifarm_token)):
    if req.check_only:
        response.status_code = status.HTTP_200_OK
        return await _call(svc(request).check(req))
    return await _call(svc(request).create(req, token.get("sub")))


@app.get("/farmer/submissions/{submission_id}", response_model=SubmissionStatus, tags=["farmer"],
         summary="Where a sent farmer is: sent, registered (with its Farmer ID), refused, or send_failed")
async def submission(submission_id: int, request: Request, _: dict = Depends(require_ifarm_token)):
    return await _call(svc(request).status(submission_id))


@app.post("/farmer/pull", response_model=PullResponse, tags=["farmer"],
          summary="Every registered farmer of a kebele (by code and/or name), optionally changed since last sync")
async def pull(req: PullRequest, request: Request, _: dict = Depends(require_ifarm_token)):
    return await _call(svc(request).pull(req))
