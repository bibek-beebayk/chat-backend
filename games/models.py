from django.db import models


class Game(models.Model):
    KIND_IN_APP = 'in_app'
    KIND_PAID = 'paid'
    KIND_CHOICES = [
        (KIND_IN_APP, 'In-app game'),
        (KIND_PAID, 'Paid game'),
    ]

    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=64, unique=True)
    kind = models.CharField(
        max_length=10,
        choices=KIND_CHOICES,
        default=KIND_IN_APP,
        db_index=True,
    )
    description = models.TextField(blank=True)
    thumbnail = models.ImageField(upload_to='game_thumbnails/', blank=True, null=True)
    download_url = models.URLField(
        max_length=500,
        blank=True,
        default='',
        help_text='Download link for paid games',
    )
    sort_order = models.PositiveIntegerField(default=0, db_index=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['sort_order', 'name']

    def __str__(self):
        return self.name
