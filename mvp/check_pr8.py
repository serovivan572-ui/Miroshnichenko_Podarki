"""Verify the MVP against a disposable database, then roll back test data."""
import json
import os
import secrets
from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "podarok.settings")

import django

django.setup()
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, OperationalError, connection, transaction
from django.test import Client, override_settings
from django.utils import timezone
from PIL import Image

from podarok.models import Account, Assignment, Attempt, Contact, Gift, Idea, Occasion


PASSWORD = "Cloud-" + secrets.token_urlsafe(21)
results = []


def new_id():
    return str(uuid4())


def post(client, route, data, status=200):
    response = client.post(route, data, content_type="application/json")
    assert response.status_code == status, (route, response.status_code, status)
    return response.json() if response.content else None


def action(client, category, operation, expected_status=200, **record):
    return post(client, "/api/change", {"action": operation, "category": category, "record": record}, expected_status)


def change(client, operation, status=200, **fields):
    return post(client, "/api/change", {"action": operation, **fields}, status)


def account():
    client = Client()
    email = f"pr8-{new_id()}@example.com"
    response = post(client, "/api/auth/register", {"email": email, "name": "Ирина", "password": PASSWORD}, 201)
    assert "password" not in response
    post(client, "/api/auth/login", {"email": email, "password": PASSWORD})
    return client, email


def check(identifier, actual):
    results.append({"id": identifier, "result": actual})
    print(f"{identifier} {actual}", flush=True)


def run():
    client, email = account()
    other, other_email = account()
    assert Account.objects.filter(email=email).count() == 1
    assert client.get("/api/state").json()["session"] == email
    check("TC-01", "Регистрация 201, ровно одна запись, вход успешен, пароль отсутствует в API.")

    before = Account.objects.count()
    post(client, "/api/auth/register", {"name": "Ирина", "email": email.upper(), "password": PASSWORD}, 409)
    sample = secrets.token_urlsafe(100)
    for length, status in [(11, 400), (12, 201), (128, 201), (129, 400)]:
        post(client, "/api/auth/register", {"name": "Граница", "email": f"{new_id()}@example.com",
                                           "password": sample[:length]}, status)
    for fields in [{"email": "incorrect"}, {"name": " "}]:
        post(client, "/api/auth/register", {"name": "Ирина", "email": f"{new_id()}@example.com",
                                           "password": PASSWORD, **fields}, 400)
    assert Account.objects.count() == before + 2
    check("TC-02", "Приняты 12 и 128 символов. 11, 129, дубликат почты, неверная почта и пустое имя отклонены.")

    cid, other_id, event_id, gift_id, second_gift, idea_id = [new_id() for _ in range(6)]
    action(client, "contacts", "create", 201, id=cid, name="Ирина", notes="Любит книги")
    action(other, "contacts", "create", 201, id=other_id, name="Другой владелец")
    saved = client.cookies["sessionid"].value
    post(client, "/api/auth/logout", {}, 204)
    stale = Client()
    stale.cookies["sessionid"] = saved
    change(stale, "seed", 401)
    post(client, "/api/auth/login", {"email": email, "password": PASSWORD})
    assert client.get("/api/state").json()["contacts"][0]["id"] == cid
    check("TC-03", "Выход 204, старая сессия получает 401 при изменении, контакт после нового входа сохранён.")

    blocked = Client()
    for index in range(5):
        response = post(blocked, "/api/auth/login", {"email": email, "password": "Неверный-пароль"}, 401)
        assert response["error"] and "sessionid" not in blocked.cookies
    post(blocked, "/api/auth/login", {"email": email, "password": PASSWORD}, 429)
    Attempt.objects.update(until=timezone.now() - timedelta(seconds=1))
    post(blocked, "/api/auth/login", {"email": email, "password": PASSWORD})
    check("TC-04", "Пять ответов 401, затем 429. После моделирования истечения паузы вход успешен.")

    with override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                           EMAIL_HOST="smtp.example.com", PUBLIC_ORIGIN="https://podarok.example"):
        reset = Client()
        post(reset, "/api/auth/restore", {"email": email})
        link = mail.outbox[-1].body.strip().splitlines()[-1]
        uid, token = link.rsplit("/", 2)[-2:]
        new_password = "New-" + secrets.token_urlsafe(24)
        post(reset, "/api/auth/reset", {"uid": uid, "token": token, "password": new_password})
        post(reset, "/api/auth/reset", {"uid": uid, "token": token, "password": PASSWORD}, 400)
        change(client, "seed", 401)
        post(client, "/api/auth/login", {"email": email, "password": PASSWORD}, 401)
        post(client, "/api/auth/login", {"email": email, "password": new_password})
    check("TC-05", "Ссылка получена тестовым почтовым бэкендом. Повтор и старый пароль отклонены, прежняя сессия отозвана. API отвечает 200/200 вместо 202/204.")

    contact_count = Contact.objects.count()
    for name in ("", "   "):
        error = action(client, "contacts", "create", 400, id=new_id(), name=name)
        assert error["field"] == "name"
        action(client, "contacts", "update", 400, id=cid, version=1, name=name)
    assert Contact.objects.get(pk=cid).notes == "Любит книги"
    assert Contact.objects.get(pk=cid).name == "Ирина"
    assert Contact.objects.count() == contact_count
    check("TC-07", "Пустое и пробельное имя отклонены при создании и изменении. Заметка сохранена.")

    action(client, "events", "create", 201, id=event_id, contactId=cid,
           title="Годовщина", date="2000-02-29", annual=True)
    action(client, "events", "update", 400, id=event_id, version=1, title="Годовщина", date="2027-02-29", annual=True)
    assert Occasion.objects.get(pk=event_id).date.isoformat() == "2000-02-29"
    check("TC-08", "29 февраля хранится без сдвига, несуществующая дата отклонена. Наступления проверяются в браузере.")

    gift_data = {"contactId": cid, "title": "Сертификат", "planned": 250000, "actual": None, "status": "PLANNED"}
    action(client, "gifts", "create", 201, id=gift_id, eventId=event_id, **gift_data)
    action(client, "gifts", "create", 201, id=second_gift, **gift_data)
    action(client, "gifts", "update", 400, id=gift_id, version=1, **{**gift_data, "title": " "})
    assert str(Gift.objects.get(pk=gift_id).occasion_id) == event_id
    assert Gift.objects.get(pk=second_gift).occasion_id is None
    third_gift = new_id()
    action(client, "gifts", "create", 201, id=third_gift, **gift_data)
    action(client, "gifts", "delete", id=second_gift, version=1)
    assert Occasion.objects.filter(pk=event_id).exists() and Contact.objects.filter(pk=cid).exists()
    assert Gift.objects.filter(pk=gift_id).exists() and Gift.objects.filter(pk=third_gift).exists()
    check("TC-09", "Созданы два плана со связью и без неё. Пустое название отклонено. Удаление плана сохранило контакт и дату.")

    assert Gift.objects.get(pk=gift_id).actual is None
    for version, actual, status in [(1, 200000, "BOUGHT"), (2, 300000, "GIVEN"), (3, 0, "PLANNED"),
                                    (4, 999999999999, "BOUGHT")]:
        action(client, "gifts", "update", id=gift_id, version=version,
               **{**gift_data, "actual": actual, "status": status, "eventId": event_id})
        row = Gift.objects.get(pk=gift_id)
        assert row.actual == Decimal(actual).scaleb(-2)
        assert row.planned - row.actual == Decimal(250000 - actual).scaleb(-2)
        assert bool(row.given_at) == (status == "GIVEN")
    saved = Gift.objects.get(pk=gift_id)
    for bad in (-1, 10**12, 2.123, "чек"):
        action(client, "gifts", "update", 400, id=gift_id, version=saved.version, **{**gift_data, "actual": bad})
    action(client, "gifts", "update", 400, id=gift_id, version=saved.version, **{**gift_data, "status": "UNKNOWN"})
    assert Gift.objects.get(pk=gift_id).actual == Decimal("9999999999.99")
    check("TC-10", "Проверены NULL, ноль, максимум, остатки 500 и −500. Четыре неверных значения отклонены.")
    check("TC-11", "Три статуса сохраняются, GIVEN записывает время, UNKNOWN отклонён. Фильтр проверяется в браузере.")

    action(client, "ideas", "create", 201, id=idea_id, title="Книга", description="Описание", url="https://example.com/")
    assert not Gift.objects.filter(source_id=idea_id).exists()
    action(client, "ideas", "update", id=idea_id, version=1, title="Новая книга")
    action(client, "ideas", "update", 400, id=idea_id, version=2, title="")
    assert client.get("/api/state").json()["ideas"][0]["title"] == "Новая книга"
    extra_idea = new_id()
    action(client, "ideas", "create", 201, id=extra_idea, title="Лишняя идея")
    action(client, "ideas", "delete", id=extra_idea, version=1)
    assert Idea.objects.filter(pk=idea_id).exists() and not Idea.objects.filter(pk=extra_idea).exists()
    check("TC-13", "Идея создана без плана, правка сохранена, пустое название отклонено, отдельная идея удалена.")

    key = new_id()
    change(client, "assign", 409, key=key, ideaId=idea_id, contactId=cid, version=1)
    transaction_body = {"key": key, "ideaId": idea_id, "contactId": cid, "version": 2}
    with patch.object(Assignment.objects, "create", side_effect=OperationalError("test rollback")):
        change(client, "assign", 503, **transaction_body)
    assert not Gift.objects.filter(source_id=idea_id).exists()
    assert not Idea.objects.get(pk=idea_id).assigned
    assert not Assignment.objects.filter(key=key).exists()
    change(client, "assign", **transaction_body)
    change(client, "assign", **transaction_body)
    change(client, "assign", 409, **{**transaction_body, "contactId": other_id})
    assert Gift.objects.filter(source_id=idea_id).count() == 1
    assert Assignment.objects.filter(key=key).count() == 1
    check("TC-14", "Один план, повтор без дубликата, старую версию и замену получателя отклонено. Форма ответа отличается от исходного API.")
    action(client, "contacts", "update", id=cid, version=1, name="Ирина Петрова")
    action(client, "contacts", "update", 409, id=cid, version=1, name="Устаревшая форма")
    assert Contact.objects.get(pk=cid).name == "Ирина Петрова"
    check("TC-16", "Старая версия получает 409. Смоделированный отказ записи журнала откатил план и отметку идеи.")

    action(other, "contacts", "update", 404, id=cid, version=2, name="Чужой")
    action(other, "gifts", "update", 404, id=gift_id, version=saved.version)
    action(client, "gifts", "create", 404, id=new_id(), **{**gift_data, "contactId": other_id})
    action(other, "gifts", "create", 404, id=new_id(), eventId=event_id, **{**gift_data, "contactId": other_id})
    assert client.get(f"/api/contact/{other_id}/photo").status_code == 404
    assert {item["id"] for item in other.get("/api/state").json()["contacts"]} == {other_id}
    action(client, "events", "delete", id=event_id, version=1)
    assert Gift.objects.get(pk=gift_id).occasion_id is None and Contact.objects.filter(pk=cid).exists()
    check("TC-15", "Связь с чужим контактом/датой отклонена, удаление даты сохранило план.")
    check("TC-17", "Чужие изменения и фото отклонены, список второго аккаунта содержит только его записи.")

    def picture(file_format):
        buffer = BytesIO()
        Image.new("RGB", (20, 20), "green").save(buffer, file_format)
        return SimpleUploadedFile(f"test.{file_format.lower()}", buffer.getvalue())

    route = f"/api/contact/{cid}/photo"
    for file_format in ("PNG", "JPEG"):
        assert client.post(route, {"photo": picture(file_format)}).status_code == 200
    assert other.get(route).status_code == 404
    assert client.post(route, {"photo": SimpleUploadedFile("fake.png", b"not an image")}).status_code == 400
    assert client.get(route)["Content-Type"] == "image/jpeg"
    action(client, "ideas", "create", 201, id=new_id(), title="Ссылка", url="http://example.com")
    action(client, "ideas", "create", 400, id=new_id(), title="Ссылка", url="file:///tmp/file")
    check("TC-19", "Подлинные PNG/JPEG приняты, подмена и file:// отклонены, прежнее фото читается.")

    protected = Client(enforce_csrf_checks=True)
    protected.cookies["sessionid"] = client.cookies["sessionid"].value
    change(protected, "seed", 403)
    session = client.session
    session["last_seen"] = int((timezone.now() - timedelta(minutes=31)).timestamp())
    session.save()
    change(client, "seed", 401)
    check("TC-21", "Запрос без CSRF отклонён, сессия после 31 минуты бездействия недействительна.")

    post(client, "/api/auth/login", {"email": email, "password": new_password})
    action(client, "contacts", "delete", id=cid, version=4)
    assert not Gift.objects.filter(contact_id=cid).exists()
    assert Contact.objects.filter(pk=other_id).exists()
    check("TC-06", "CRUD и связанное удаление проверены на сервере. Поиск проверяется в браузере.")

    change(other, "delete-account", 400, password="Неверный-пароль")
    assert Account.objects.filter(email=other_email).exists()
    change(other, "delete-account", password=PASSWORD)
    assert not Account.objects.filter(email=other_email).exists()
    assert not Contact.objects.filter(pk=other_id).exists()
    check("TC-24", "Неверный пароль сохранил аккаунт, правильный удалил его вместе с контактом. API вернул 200 вместо 202.")

    with connection.cursor() as cursor:
        tables = connection.introspection.table_names(cursor)
        assert all(f"podarok_{name}" in tables for name in ("account", "contact", "occasion", "idea", "gift", "attempt", "assignment"))
        constraints = connection.introspection.get_constraints(cursor, Gift._meta.db_table)
        assert "nonnegative_gift_expense" in constraints
        assert any(value["foreign_key"] == (Contact._meta.db_table, "id") for value in constraints.values())
    with transaction.atomic():
        try:
            with transaction.atomic():
                Idea.objects.create(owner=Account.objects.get(email=email), title="Неверная цена", cost=Decimal("-1"))
        except IntegrityError:
            pass
        else:
            raise AssertionError("Database did not reject negative amount")
    check("PR8-DB", "Таблицы, внешний ключ плана и CHECK подтверждены. PostgreSQL отклонил отрицательную цену.")


if __name__ == "__main__":
    if not connection.settings_dict["NAME"].endswith("_pr8"):
        raise SystemExit("Use a disposable database whose name ends with _pr8.")
    with override_settings(ALLOWED_HOSTS=["testserver"]), transaction.atomic():
        run()
        transaction.set_rollback(True)
    if len(os.sys.argv) > 1:
        Path(os.sys.argv[1]).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
