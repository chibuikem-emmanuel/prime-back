from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F
from rest_framework import generics, permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.views import TokenObtainPairView

from backy.notifications import send_user_email
from investments.models import Transaction
from .serializers import (
    CustomTokenObtainPairSerializer,
    RegisterSerializer,
    UserProfileSerializer,
)

User = get_user_model()

INSTANT_SIGNUP_BONUS = Decimal("5.00")


class CustomTokenObtainPairView(TokenObtainPairView):
    serializer_class = CustomTokenObtainPairSerializer


class UserProfileView(generics.RetrieveUpdateAPIView):
    serializer_class = UserProfileSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_object(self):
        return self.request.user


class UserReferralsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, *args, **kwargs):
        user = request.user
        referred_qs = User.objects.filter(referred_by=user).order_by("-date_joined")
        referrals = [
            {
                "id": u.id,
                "displayName": u.username or u.email,
                "username": u.username or "",
                "date": u.date_joined.strftime("%Y-%m-%d") if u.date_joined else "—",
                "status": "Confirmed",
                "reward": float(INSTANT_SIGNUP_BONUS),
            }
            for u in referred_qs
        ]

        origin = request.headers.get("Origin") or f"{request.scheme}://{request.get_host()}"
        code = str(user.id)

        return Response(
            {
                "referralCode": code,
                "referralLink": f"{origin.rstrip('/')}/register?ref={code}",
                "stats": {
                    "totalReferrals": referred_qs.count(),
                    "totalCommission": float(
                        getattr(user, "referral_bonus_earned", Decimal("0.00")) or Decimal("0.00")
                    ),
                },
                "referrals": referrals,
            },
            status=status.HTTP_200_OK,
        )


class RegisterView(generics.CreateAPIView):
    queryset = User.objects.all()
    serializer_class = RegisterSerializer
    permission_classes = [permissions.AllowAny]

    def perform_create(self, serializer):
        referred_by_code = self.request.data.get("referred_by")

        with transaction.atomic():
            new_user = serializer.save()

            if referred_by_code:
                clean_ref = str(referred_by_code).strip()
                referrer = None
                if clean_ref.isdigit():
                    referrer = (
                        User.objects.select_for_update()
                        .filter(pk=int(clean_ref))
                        .first()
                    )

                if referrer and referrer != new_user and hasattr(new_user, "referred_by"):
                    new_user.referred_by = referrer
                    new_user.save(update_fields=["referred_by"])

                    update_kwargs = {"balance": F("balance") + INSTANT_SIGNUP_BONUS}
                    if hasattr(referrer, "referral_bonus_earned"):
                        update_kwargs["referral_bonus_earned"] = (
                            F("referral_bonus_earned") + INSTANT_SIGNUP_BONUS
                        )
                    User.objects.filter(pk=referrer.pk).update(**update_kwargs)

                    try:
                        Transaction.objects.create(
                            user=referrer,
                            transaction_type="REFERRAL_BONUS",
                            amount=INSTANT_SIGNUP_BONUS,
                            status="APPROVED",
                        )
                    except Exception as tx_err:
                        print(f"--- WARNING: Referral transaction log failed: {tx_err} ---")

        if new_user.email:
            send_user_email(
                to_email=new_user.email,
                subject="Welcome to Growth Assets - Account Created",
                message=(
                    f"Hi {new_user.username},\n\n"
                    f"Welcome to Growth Assets! Your account has been created successfully.\n"
                    f"You can now sign in to your dashboard to view investment plans, make deposits, and track your account.\n\n"
                    f"If you did not create this account, please contact support immediately."
                ),
            )