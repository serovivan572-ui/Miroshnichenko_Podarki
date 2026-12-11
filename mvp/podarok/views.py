import json
import re
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from urllib.parse import urlsplit
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import URLValidator, validate_email
from django.db import IntegrityError, OperationalError, connection, transaction
from django.db.models import F
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST
from PIL import Image, UnidentifiedImageError

from .models import Account, Assignment, Attempt, Contact, Gift, Idea, Occasion


class Problem(Exception):
    def __init__(self, message, status=400, field=None):
        self.message = message
        self.status = status
        self.field = field


def fail(problem):
    return JsonResponse({"error": problem.message, "field": problem.field}, status=problem.status)


def csrf_failure(request, reason=""):
    return fail(Problem("Обновите страницу и повторите действие.", 403))


def limit_session(get_response):
    def middleware(request):
        if request.user.is_authenticated:
            now = int(timezone.now().timestamp())
            created = request.session.get("started_at", 0)
            last_seen = request.session.get("last_seen", created)
            if now - created >= 86400 or now - last_seen >= 1800:
                logout(request)
            elif now - last_seen >= 60:
                request.session["last_seen"] = now
        response = get_response(request)
        if request.path.startswith("/api/"):
            response["Cache-Control"] = "no-store"
        response["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        return response
    return middleware


@require_GET
@ensure_csrf_cookie
@never_cache
def index(request):
    return render(request, "index.html")


@require_GET
def health(request):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    return JsonResponse({"status": "ok"})


def payload(request):
    try:
        value = json.loads(request.body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise Problem("Не удалось прочитать данные формы.") from exc
    if not isinstance(value, dict):
        raise Problem("Не удалось прочитать данные формы.")
    return value


def text(data, field, limit, required=False):
    value = data.get(field, "")
    if not isinstance(value, str) or "\x00" in value:
        raise Problem("Укажите текстовое значение.", field=field)
    value = value.strip()
    if required and not value:
        raise Problem("Заполните это поле.", field=field)
    if len(value) > limit:
        raise Problem(f"Не более {limit} символов.", field=field)
    return value


def email_value(data):
    value = text(data, "email", 254, True).lower()
    try:
        validate_email(value)
    except ValidationError as exc:
        raise Problem("Введите корректную электронную почту.", field="email") from exc
    return value


def password_value(data, new=False):
    value = data.get("password")
    if not isinstance(value, str) or not 12 <= len(value) <= 128:
        raise Problem("Введите пароль от 12 до 128 символов.", field="password")
    if new:
        try:
            validate_password(value)
        except ValidationError as exc:
            raise Problem("Выберите более сложный пароль.", field="password") from exc
    return value


def sign_in(request, account):
    login(request, account, backend="django.contrib.auth.backends.ModelBackend")
    now = int(timezone.now().timestamp())
    request.session.update({"started_at": now, "last_seen": now})


def reserve_attempt(request, account_key, action, limit):
    address = request.META.get("REMOTE_ADDR", "")
    key = sha256(f"{action}:{account_key}:{address}".encode()).hexdigest()
    now = timezone.now()
    with transaction.atomic():
        attempt, _ = Attempt.objects.select_for_update().get_or_create(
            key=key, defaults={"until": now + timedelta(minutes=15)}
        )
        if attempt.until <= now:
            attempt.until = now + timedelta(minutes=15)
            attempt.count = 0
        if attempt.count >= limit:
            raise Problem("Слишком много попыток. Попробуйте через 15 минут.", 429)
        attempt.count += 1
        attempt.save(update_fields=["count", "until"])
    return key


def reset_password(data):
    try:
        uid = int(data.get("uid", ""))
        if not 0 < uid < 2**63:
            raise ValueError
    except (ValueError, TypeError):
        raise Problem("Ссылка недействительна. Запросите новую.", 400) from None
    account = Account.objects.select_for_update().filter(pk=uid).first()
    token = text(data, "token", 128)
    if account is None or not default_token_generator.check_token(account, token):
        raise Problem("Ссылка недействительна. Запросите новую.", 400)
    account.set_password(password_value(data, new=True))
    account.save(update_fields=["password"])


@require_POST
def authentication(request, action):
    try:
        data = payload(request)
        if action == "logout":
            logout(request)
            return HttpResponse(status=204)
        elif action == "register":
            email = email_value(data)
            reserve_attempt(request, "", action, 12)
            name = text(data, "name", 100, True)
            password = password_value(data, new=True)
            try:
                with transaction.atomic():
                    Account.objects.create_user(username=uuid4().hex, email=email, first_name=name, password=password)
            except IntegrityError as exc:
                raise Problem("Этот адрес уже используется. Войдите или восстановите доступ.", 409, "email") from exc
            return JsonResponse({"ok": True}, status=201)
        elif action == "login":
            email = email_value(data)
            password = password_value(data)
            reserve_attempt(request, "", action, 50)
            key = reserve_attempt(request, email, action, 5)
            account = Account.objects.filter(email=email).only("username").first()
            signed_in = authenticate(request, username=account.username if account else "", password=password)
            if signed_in is None:
                raise Problem("Проверьте почту и пароль.", 401, "email")
            Attempt.objects.filter(pk=key).delete()
            sign_in(request, signed_in)
        elif action == "restore":
            if not (settings.EMAIL_HOST and settings.PUBLIC_ORIGIN):
                raise Problem("Восстановление по почте пока недоступно.", 503)
            email = email_value(data)
            reserve_attempt(request, "", action, 10)
            account = Account.objects.filter(email=email, is_active=True).first()
            if account and account.has_usable_password():
                token = default_token_generator.make_token(account)
                link = f"{settings.PUBLIC_ORIGIN.rstrip('/')}/#/reset-password/{account.pk}/{token}"
                send_mail("Восстановление доступа к приложению Подарок",
                          f"Откройте ссылку в течение 30 минут.\n\n{link}",
                          settings.DEFAULT_FROM_EMAIL, [account.email], fail_silently=True)
        elif action == "reset":
            reserve_attempt(request, "", action, 20)
            with transaction.atomic():
                reset_password(data)
        else:
            raise Problem("Действие недоступно.", 404)
        return JsonResponse({"ok": True})
    except Problem as exc:
        return fail(exc)


def minor(amount):
    return None if amount is None else int(amount * 100)


def own_records(account):
    return {
        "contacts": Contact.objects.filter(owner=account),
        "events": Occasion.objects.filter(contact__owner=account),
        "ideas": Idea.objects.filter(owner=account, assigned=False),
        "gifts": Gift.objects.filter(contact__owner=account),
    }


def base(record):
    return {"id": str(record.pk), "version": record.version}


def snapshot(account):
    empty = {"session": None, "accounts": [], "contacts": [], "events": [], "ideas": [], "gifts": []}
    if not account.is_authenticated:
        return empty
    records = own_records(account)
    return {
        "session": account.email,
        "accounts": [{"email": account.email, "name": account.first_name, "timezone": account.zone,
                      "demoLoaded": account.demo_loaded}],
        "contacts": [
            {**base(c), "owner": account.email, "name": c.name, "notes": c.notes,
             "tone": c.pk.int % 4, "photo": bool(c.photo_type)}
            for c in records["contacts"].defer("photo")
        ],
        "events": [
            {**base(e), "contactId": str(e.contact_id), "title": e.title, "date": e.date.isoformat(),
             "annual": e.annual} for e in records["events"]
        ],
        "ideas": [
            {**base(i), "owner": account.email, "title": i.title, "description": i.description,
             "url": i.url, "cost": minor(i.cost), "assigned": False} for i in records["ideas"]
        ],
        "gifts": [
            {**base(g), "contactId": str(g.contact_id), "title": g.title, "description": g.description,
             "url": g.url, "planned": minor(g.planned), "actual": minor(g.actual), "status": g.status,
             "eventId": str(g.occasion_id or ""), "sourceId": str(g.source_id or "")}
            for g in records["gifts"]
        ],
    }


@require_GET
def state(request):
    return JsonResponse({**snapshot(request.user), "mailReady": bool(settings.EMAIL_HOST and settings.PUBLIC_ORIGIN)})


def uuid_value(value, field="id"):
    try:
        return UUID(str(value))
    except (ValueError, AttributeError) as exc:
        raise Problem("Выберите существующую запись.", 404, field) from exc


def owned(query, key, field="id"):
    value = query.filter(pk=uuid_value(key, field)).first()
    if value is None:
        raise Problem("Запись недоступна или уже удалена.", 404, field)
    return value


def amount(data, field, optional=True):
    value = data.get(field)
    if value is None and optional:
        return None
    if type(value) is not int or not 0 <= value <= 999999999999:
        raise Problem("Введите неотрицательную сумму с точностью до копейки.", field=field)
    return Decimal(value).scaleb(-2)


def description(data):
    url = text(data, "url", 2048)
    if url:
        try:
            URLValidator(schemes=["http", "https"])(url)
        except ValidationError as exc:
            raise Problem("Введите полную ссылку http:// или https://.", field="url") from exc
        try:
            parts = urlsplit(url)
        except ValueError as exc:
            raise Problem("Проверьте адрес ссылки.", field="url") from exc
        if not parts.hostname or parts.username or parts.password:
            raise Problem("Введите ссылку без логина и пароля.", field="url")
    return {"title": text(data, "title", 200, True), "description": text(data, "description", 4000), "url": url}


def check_quota(records, category):
    exceeds = (
        (category == "contacts" and records["contacts"].count() >= 1000)
        or (category == "events" and records["events"].count() >= 5000)
        or (category in ("ideas", "gifts") and records["ideas"].count() + records["gifts"].count() >= 10000)
    )
    if exceeds:
        raise Problem("Достигнут лимит записей. Удалите ненужные записи.", 409)


def update_record(records, account, category, action, data):
    query = records.get(category)
    if query is None:
        raise Problem("Раздел недоступен.", 404)
    key = uuid_value(data.get("id"))
    record = None if action == "create" else owned(query, key)
    if record and (type(data.get("version")) is not int or record.version != data["version"]):
        raise Problem("Запись уже изменилась. Обновите страницу перед повтором.", 409)
    if action == "delete":
        if category == "events":
            records["gifts"].filter(occasion=record).update(version=F("version") + 1)
        record.delete()
        return 200
    if action not in ("create", "update"):
        raise Problem("Действие недоступно.", 404)
    if action == "create":
        if query.filter(pk=key).exists():
            return 200
        check_quota(records, category)
    if category == "contacts":
        values = {"owner": account, "name": text(data, "name", 100, True), "notes": text(data, "notes", 4000)}
    elif category == "events":
        date_input = text(data, "date", 10, True)
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date_input):
                raise ValueError
            parsed = date.fromisoformat(date_input)
        except ValueError as exc:
            raise Problem("Укажите действительную дату.", field="date") from exc
        if type(data.get("annual")) is not bool:
            raise Problem("Укажите частоту события.", field="annual")
        parent = record.contact if record else owned(records["contacts"], data.get("contactId"), "contactId")
        values = {"contact": parent, "date": parsed, "title": text(data, "title", 120, True), "annual": data["annual"]}
    elif category == "ideas":
        values = {**description(data), "owner": account, "cost": amount(data, "cost")}
    else:
        parent = record.contact if record else owned(records["contacts"], data.get("contactId"), "contactId")
        occasion = None
        if data.get("eventId"):
            occasion = owned(records["events"].filter(contact=parent), data["eventId"], "eventId")
        status = data.get("status")
        if status not in Gift.Status.values:
            raise Problem("Выберите статус подарка.", field="status")
        given_at = (getattr(record, "given_at", None) or timezone.now()) if status == Gift.Status.GIVEN else None
        values = {**description(data), "contact": parent, "occasion": occasion, "status": status,
                  "given_at": given_at, "planned": amount(data, "planned", False), "actual": amount(data, "actual")}
    if record:
        for field, value in values.items():
            setattr(record, field, value)
        record.version += 1
        record.save(update_fields=[*values, "version"])
        return 200
    else:
        query.model.objects.create(id=key, **values)
        return 201


def assign(records, account, data):
    key = uuid_value(data.get("key"))
    idea_id = uuid_value(data.get("ideaId"))
    contact_id = uuid_value(data.get("contactId"), "contactId")
    previous = Assignment.objects.filter(owner=account, key=key).first()
    if previous:
        if (previous.idea_id, previous.contact_id) != (idea_id, contact_id):
            raise Problem("Эта команда уже использована с другими данными.", 409)
        return
    contact = owned(records["contacts"], contact_id, "contactId")
    idea = owned(Idea.objects.filter(owner=account), idea_id)
    if idea.assigned:
        raise Problem("Эта идея уже назначена. Обновите список идей.", 409)
    if type(data.get("version")) is not int or data["version"] != idea.version:
        raise Problem("Идея уже изменилась. Обновите список идей.", 409)
    gift = Gift.objects.create(contact=contact, source=idea, title=idea.title,
                               description=idea.description, url=idea.url)
    idea.assigned = True
    idea.version += 1
    idea.save(update_fields=["assigned", "version"])
    Assignment.objects.create(owner=account, key=key, idea_id=idea_id, contact_id=contact_id, gift_id=gift.pk)


def seed_demo(account):
    if account.demo_loaded:
        return
    records = own_records(account)
    if any(query.exists() for query in records.values()):
        raise Problem("Демонстрационные записи можно добавить в пустой аккаунт.", 409)
    today = timezone.now().astimezone(ZoneInfo(account.zone)).date()
    for offset, name, event, gift, plan, spent in [
        (3, "Анна Миронова", "День рождения", "Керамическая ваза", 3500, None),
        (8, "Максим", "Годовщина", "Набор кофе", 2400, 2190),
        (19, "Елена", "Семейный праздник", "Книга о Магадане", 1800, 2300),
    ]:
        contact = Contact.objects.create(owner=account, name=name)
        occasion = Occasion.objects.create(contact=contact, title=event, date=today + timedelta(days=offset))
        Gift.objects.create(contact=contact, occasion=occasion, title=gift, planned=plan, actual=spent,
                            status=Gift.Status.PLANNED if spent is None else Gift.Status.BOUGHT)
    Idea.objects.bulk_create([
        Idea(owner=account, title="Мастер-класс по керамике", description="Сделать чашку своими руками", cost=4500),
        Idea(owner=account, title="Фотоальбом", description="Напечатать снимки семейной поездки", cost=1800),
    ])
    account.demo_loaded = True
    account.save(update_fields=["demo_loaded"])


@require_POST
def change(request):
    if not request.user.is_authenticated:
        return fail(Problem("Сеанс завершён. Войдите снова.", 401))
    try:
        data = payload(request)
        operation = data.get("action")
        status = 200
        with transaction.atomic():
            account = Account.objects.select_for_update().filter(pk=request.user.pk).first()
            if account is None:
                raise Problem("Сеанс завершён. Войдите снова.", 401)
            records = own_records(account)
            if operation == "assign":
                assign(records, account, data)
            elif operation == "seed":
                seed_demo(account)
            elif operation == "profile":
                zone = text(data, "timezone", 60, True)
                try:
                    ZoneInfo(zone)
                except (ValueError, ZoneInfoNotFoundError) as exc:
                    raise Problem("Выберите часовой пояс.", field="timezone") from exc
                account.first_name = text(data, "displayName", 100, True)
                account.zone = zone
                account.save(update_fields=["first_name", "zone"])
            elif operation == "delete-account":
                key = reserve_attempt(request, str(account.pk), operation, 5)
                if not account.check_password(password_value(data)):
                    return fail(Problem("Проверьте текущий пароль.", 400, "password"))
                Attempt.objects.filter(pk=key).delete()
                account.delete()
                logout(request)
            else:
                record = data.get("record")
                if not isinstance(record, dict) or not isinstance(data.get("category"), str):
                    raise Problem("Действие недоступно.", 404)
                status = update_record(records, account, data["category"], operation, record)
        return JsonResponse(snapshot(request.user), status=status)
    except Problem as exc:
        return fail(exc)
    except IntegrityError:
        return fail(Problem("Запись уже существует или изменилась. Обновите страницу.", 409))
    except OperationalError:
        return fail(Problem("Сохранение не подтверждено. Проверьте запись и повторите действие.", 503))


def normalized_photo(upload):
    if upload is None:
        raise Problem("Выберите фотографию.", field="photo")
    if upload.size > 2_000_000:
        raise Problem("Размер фотографии не должен превышать 2 МБ.", field="photo")
    try:
        with Image.open(upload) as photo:
            if photo.format not in ("PNG", "JPEG") or photo.width * photo.height > 16_000_000:
                raise ValueError
            photo.load()
            image = photo.convert("RGB")
            image.thumbnail((600, 600))
            out = BytesIO()
            image.save(out, "JPEG", quality=86)
            return out.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, ValueError) as exc:
        raise Problem("Выберите обычное изображение JPEG или PNG.", field="photo") from exc


def contact_photo(request, contact_id):
    if not request.user.is_authenticated:
        return fail(Problem("Запись недоступна.", 404))
    query = Contact.objects.filter(owner=request.user)
    try:
        if request.method == "GET":
            item = owned(query, contact_id)
            if item.photo is None:
                raise Problem("Фотография не найдена.", 404)
            return HttpResponse(bytes(item.photo), content_type="image/jpeg")
        if request.method == "POST":
            remove = request.POST.get("remove") == "1"
            picture = None if remove else normalized_photo(request.FILES.get("photo"))
            if not query.filter(pk=contact_id).update(photo=picture, photo_type="" if remove else "jpeg", version=F("version") + 1):
                raise Problem("Запись недоступна.", 404)
            return JsonResponse(snapshot(request.user))
        return fail(Problem("Метод недоступен.", 405))
    except Problem as exc:
        return fail(exc)
