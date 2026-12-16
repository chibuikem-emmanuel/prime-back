from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    username = models.CharField(max_length=150, unique=True, blank=True, null=True)
    email = models.EmailField(unique=True)
    phone_number = models.CharField(max_length=20, blank=True, null=True)
    balance = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)
    total_invested = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)
    total_earned = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)
    is_blacklisted = models.BooleanField(default=False)

    # Wallet / payout fields referenced by UserProfileSerializer
    btc_address = models.CharField(max_length=255, blank=True, null=True, default='')
    usdt_trc20 = models.CharField(max_length=255, blank=True, null=True, default='')
    usdt_erc20 = models.CharField(max_length=255, blank=True, null=True, default='')
    eth_address = models.CharField(max_length=255, blank=True, null=True, default='')
    bnb_address = models.CharField(max_length=255, blank=True, null=True, default='')

    # Referral system fields
    referred_by = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='referrals'
    )
    referral_bonus_earned = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)

    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = ['username']

    def __str__(self):
        return self.email