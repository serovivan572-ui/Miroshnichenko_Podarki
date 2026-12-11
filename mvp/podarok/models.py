from uuid import uuid4

from django.contrib.auth.models import AbstractUser
from django.db import models
from django.db.models import Q


class Account(AbstractUser):
    email = models.EmailField(unique=True)
    zone = models.CharField(max_length=60, default="Asia/Magadan")
    demo_loaded = models.BooleanField(default=False)


class Record(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        abstract = True


class Contact(Record):
    owner = models.ForeignKey(Account, on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    notes = models.TextField(blank=True)
    photo = models.BinaryField(null=True, editable=False)
    photo_type = models.CharField(max_length=10, blank=True)

    class Meta:
        ordering = ["name", "id"]
        indexes = [models.Index(fields=["owner", "name"])]


class Occasion(Record):
    contact = models.ForeignKey(Contact, on_delete=models.CASCADE)
    title = models.CharField(max_length=120)
    date = models.DateField()
    annual = models.BooleanField(default=True)

    class Meta:
        ordering = ["date", "id"]


class Idea(Record):
    owner = models.ForeignKey(Account, on_delete=models.CASCADE)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    url = models.URLField(max_length=2048, blank=True)
    cost = models.DecimalField(max_digits=12, decimal_places=2, null=True)
    assigned = models.BooleanField(default=False)

    class Meta:
        ordering = ["title", "id"]
        constraints = [models.CheckConstraint(condition=Q(cost__gte=0), name="nonnegative_idea_cost")]


class Gift(Record):
    class Status(models.TextChoices):
        PLANNED = "PLANNED", "В планах"
        BOUGHT = "BOUGHT", "Куплен"
        GIVEN = "GIVEN", "Подарен"

    contact = models.ForeignKey(Contact, on_delete=models.CASCADE)
    occasion = models.ForeignKey(Occasion, null=True, on_delete=models.SET_NULL)
    source = models.OneToOneField(Idea, null=True, on_delete=models.SET_NULL)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    url = models.URLField(max_length=2048, blank=True)
    planned = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    actual = models.DecimalField(max_digits=12, decimal_places=2, null=True)
    status = models.CharField(max_length=7, choices=Status.choices, default=Status.PLANNED)
    given_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ["title", "id"]
        constraints = [
            models.CheckConstraint(condition=Q(planned__gte=0), name="nonnegative_gift_plan"),
            models.CheckConstraint(condition=Q(actual__gte=0), name="nonnegative_gift_expense"),
            models.CheckConstraint(
                condition=Q(status="GIVEN", given_at__isnull=False)
                | Q(status__in=["PLANNED", "BOUGHT"], given_at__isnull=True),
                name="gift_valid_status",
            ),
        ]


class Assignment(models.Model):
    owner = models.ForeignKey(Account, on_delete=models.CASCADE)
    key = models.UUIDField()
    idea_id = models.UUIDField()
    contact_id = models.UUIDField()
    gift_id = models.UUIDField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner", "key"], name="assignment_once")]


class Attempt(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    until = models.DateTimeField(db_index=True)
    count = models.PositiveIntegerField(default=0)
