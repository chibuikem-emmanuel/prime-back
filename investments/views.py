from decimal import Decimal
import uuid

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework import generics, permissions, serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.serializers import RegisterSerializer
from backy.notifications import send_admin_alert, send_user_email
from .models import (
    ActiveInvestment,
    Deposit,
    InvestmentPlan,
    ProcessingGateway,
    Transaction,
    UserInvestment,
    WithdrawalRequest,
)
from .serializers import InvestmentPlanSerializer, UserInvestmentSerializer

User = get_user_model()
INSTANT_SIGNUP_BONUS = Decimal("5.00")


def _get_balance_holder(user):
    if hasattr(user, "balance"):
        return user, "balance"
    profile = getattr(user, "profile", None)
    if profile is not None and hasattr(profile, "balance"):
        return profile, "balance"
    return user, "balance"


def resolve_user_wallet_for_method(user, method, explicit_wallet=""):
    if explicit_wallet and str(explicit_wallet).strip():
        return str(explicit_wallet).strip()
    key = (method or "").strip().upper()
    method_map = {
        "USDT TRC20": "usdt_trc20",
        "TRC20": "usdt_trc20",
        "USDT ERC20": "usdt_erc20",
        "ERC20": "usdt_erc20",
        "BTC": "btc_address",
        "BITCOIN": "btc_address",
        "ETH": "eth_address",
        "ETHEREUM": "eth_address",
        "BNB": "bnb_address",
    }
    preferred = method_map.get(key)
    for field in ([preferred] if preferred else []) + [
        "usdt_trc20",
        "usdt_erc20",
        "btc_address",
        "eth_address",
        "bnb_address",
    ]:
        if not field:
            continue
        val = getattr(user, field, None)
        if val and str(val).strip():
            return str(val).strip()
    return ""


class InvestmentPlanListView(generics.ListAPIView):
    queryset = InvestmentPlan.objects.filter(is_active=True).order_by("id")
    serializer_class = InvestmentPlanSerializer
    permission_classes = [permissions.AllowAny]


class UserInvestmentCreateView(generics.CreateAPIView):
    serializer_class = UserInvestmentSerializer
    permission_classes = [IsAuthenticated]

    def perform_create(self, serializer):
        plan = serializer.validated_data["plan"]
        amount = Decimal(str(serializer.validated_data["amount"]))
        with transaction.atomic():
            user = User.objects.select_for_update().get(pk=self.request.user.pk)
            holder, bal_field = _get_balance_holder(user)
            current = Decimal(str(getattr(holder, bal_field, 0) or 0))
            if current < amount:
                raise serializers.ValidationError("Insufficient balance for this investment.")
            setattr(holder, bal_field, (current - amount).quantize(Decimal("0.01")))
            holder.save()

            expected_return = amount + (
                amount
                * (Decimal(str(plan.daily_profit)) / Decimal("100.00"))
                * Decimal(str(plan.duration_days))
            )
            end_date = timezone.now() + timezone.timedelta(days=int(plan.duration_days))
            serializer.save(user=user, expected_return=expected_return, end_date=end_date)


class UserDepositCreateView(generics.GenericAPIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        try:
            amount = Decimal(str(request.data.get("amount", 0)))
            gateway = request.data.get("gateway") or request.data.get("method", "USDT TRC20")
            plan_id = request.data.get("plan_id")
            wallet_address = str(request.data.get("wallet_address") or "").strip()
            note = str(request.data.get("note") or "").strip()
        except (ValueError, TypeError):
            return Response({"error": "Invalid deposit amount."}, status=status.HTTP_400_BAD_REQUEST)

        if amount <= 0:
            return Response({"error": "Amount must be greater than zero."}, status=status.HTTP_400_BAD_REQUEST)

        plan = InvestmentPlan.objects.filter(pk=plan_id).first() if plan_id else None
        if plan:
            if amount < plan.min_deposit:
                return Response(
                    {"error": f"Minimum deposit is ${plan.min_deposit}."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if plan.max_deposit and amount > plan.max_deposit:
                return Response(
                    {"error": f"Maximum deposit is ${plan.max_deposit}."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        unique_tx_id = (
            str(request.data.get("transaction_id") or "").strip()
            or f"TX-{uuid.uuid4().hex[:10].upper()}"
        )

        with transaction.atomic():
            deposit = Deposit.objects.create(
                user=request.user,
                plan=plan,
                gateway=gateway,
                amount=amount,
                wallet_address=wallet_address,
                note=note,
                transaction_id=unique_tx_id,
                status="PENDING",
            )
            Transaction.objects.get_or_create(
                transaction_id=unique_tx_id,
                defaults={
                    "user": request.user,
                    "transaction_type": "INVESTMENT" if plan else "DEPOSIT",
                    "amount": amount,
                    "payment_method": gateway,
                    "note": note,
                    "status": "PENDING",
                },
            )

        send_admin_alert(
            title="💰 New Deposit Submitted",
            message=f"User: {request.user.username}\nAmount: ${amount:,.2f}\nGateway: {gateway}\nRef: {unique_tx_id}",
            priority="urgent",
            tags="moneybag",
        )
        if request.user.email:
            send_user_email(
                to_email=request.user.email,
                subject=f"Deposit Request Submitted - {unique_tx_id}",
                message=f"Hi {request.user.username},\n\nYour deposit of ${amount:,.2f} ({unique_tx_id}) is PENDING.",
            )
        return Response(
            {
                "success": True,
                "message": f"Deposit request of ${amount:.2f} submitted! Awaiting admin confirmation.",
                "deposit_id": deposit.id,
                "transaction_id": unique_tx_id,
            },
            status=status.HTTP_201_CREATED,
        )


class UserWithdrawalCreateView(generics.GenericAPIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        try:
            amount = Decimal(str(request.data.get("amount", 0)))
            method = request.data.get("method") or request.data.get("gateway", "USDT TRC20")
            raw_wallet = request.data.get("wallet_address") or request.data.get("payout_address") or ""
        except (ValueError, TypeError):
            return Response({"error": "Invalid withdrawal amount."}, status=status.HTTP_400_BAD_REQUEST)

        if amount <= 0:
            return Response({"error": "Amount must be greater than zero."}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            user = User.objects.select_for_update().get(pk=request.user.pk)
            holder, bal_field = _get_balance_holder(user)
            current_balance = Decimal(str(getattr(holder, bal_field, 0) or 0))
            if current_balance < amount:
                return Response(
                    {"error": "Insufficient balance for this withdrawal."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            resolved_wallet = resolve_user_wallet_for_method(user, method, raw_wallet)
            unique_tx_id = f"WTH-{uuid.uuid4().hex[:10].upper()}"

            setattr(holder, bal_field, (current_balance - amount).quantize(Decimal("0.01")))
            holder.save()

            withdrawal = WithdrawalRequest.objects.create(
                user=user,
                amount=amount,
                method=method,
                wallet_address=resolved_wallet,
                transaction_id=unique_tx_id,
                status="PENDING",
            )
            Transaction.objects.create(
                user=user,
                transaction_type="WITHDRAWAL",
                amount=amount,
                payment_method=method,
                transaction_id=unique_tx_id,
                status="PENDING",
            )

        send_admin_alert(
            title="🚨 New Withdrawal Request",
            message=f"User: {user.username}\nAmount: ${amount:,.2f}\nMethod: {method}\nWallet: {resolved_wallet or 'N/A'}",
            priority="urgent",
            tags="rotating_light",
        )
        if user.email:
            send_user_email(
                to_email=user.email,
                subject=f"Withdrawal Request Received (#{withdrawal.id})",
                message=f"Hi {user.username},\n\nWithdrawal #{withdrawal.id} for ${amount:,.2f} is PENDING.",
            )
        return Response(
            {
                "success": True,
                "message": f"Withdrawal request of ${amount:.2f} submitted successfully!",
                "withdrawal_id": withdrawal.id,
                "transaction_id": unique_tx_id,
                "wallet_address": resolved_wallet,
            },
            status=status.HTTP_201_CREATED,
        )


class UserTransactionListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        txs = Transaction.objects.filter(user=request.user).order_by("-created_at")
        return Response(
            [
                {
                    "id": tx.id,
                    "type": tx.transaction_type,
                    "amount": float(tx.amount),
                    "status": tx.status,
                    "method": tx.payment_method or "USDT TRC20",
                    "transaction_id": tx.transaction_id or "",
                    "date": tx.created_at.strftime("%b-%d-%Y %I:%M %p") if tx.created_at else "",
                }
                for tx in txs
            ],
            status=status.HTTP_200_OK,
        )


class UserDepositsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        deposits = (
            Deposit.objects.select_related("plan")
            .filter(user=request.user)
            .order_by("-created_at")
        )
        return Response(
            [
                {
                    "id": d.id,
                    "plan_name": d.plan.name if d.plan else None,
                    "gateway": d.gateway,
                    "wallet_address": d.wallet_address or "",
                    "note": d.note or "",
                    "amount": str(d.amount),
                    "transaction_id": d.transaction_id,
                    "status": d.status,
                    "created_at": d.created_at.strftime("%Y-%m-%d %H:%M"),
                }
                for d in deposits
            ],
            status=status.HTTP_200_OK,
        )

    def post(self, request, *args, **kwargs):
        return UserDepositCreateView().post(request, *args, **kwargs)


class UserWithdrawalsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        withdrawals = WithdrawalRequest.objects.filter(user=request.user).order_by("-created_at")
        return Response(
            [
                {
                    "id": w.id,
                    "gateway": w.method,
                    "method": w.method,
                    "amount": str(w.amount),
                    "wallet_address": w.wallet_address,
                    "transaction_id": w.transaction_id or "",
                    "status": w.status,
                    "created_at": w.created_at.strftime("%Y-%m-%d %H:%M"),
                }
                for w in withdrawals
            ],
            status=status.HTTP_200_OK,
        )

    def post(self, request, *args, **kwargs):
        return UserWithdrawalCreateView().post(request, *args, **kwargs)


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
                referrer = (
                    User.objects.filter(pk=int(clean_ref)).first()
                    if clean_ref.isdigit()
                    else None
                )
                if referrer and referrer != new_user and hasattr(new_user, "referred_by"):
                    new_user.referred_by = referrer
                    new_user.save(update_fields=["referred_by"])
                    referrer.balance = (referrer.balance or Decimal("0.00")) + INSTANT_SIGNUP_BONUS
                    if hasattr(referrer, "referral_bonus_earned"):
                        referrer.referral_bonus_earned = (
                            referrer.referral_bonus_earned or Decimal("0.00")
                        ) + INSTANT_SIGNUP_BONUS
                        referrer.save(update_fields=["balance", "referral_bonus_earned"])
                    else:
                        referrer.save(update_fields=["balance"])
                    Transaction.objects.create(
                        user=referrer,
                        transaction_type="REFERRAL_BONUS",
                        amount=INSTANT_SIGNUP_BONUS,
                        status="APPROVED",
                    )


class UserDashboardStatsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        user = request.user
        total_deposit = (
            Deposit.objects.filter(user=user, status="APPROVED").aggregate(total=Sum("amount"))["total"]
            or Decimal("0.00")
        )
        all_investments = (
            ActiveInvestment.objects.select_related("plan")
            .filter(user=user)
            .order_by("-start_date")
        )
        for inv in all_investments:
            inv.check_and_update_expiry()

        active_investment_total = (
            ActiveInvestment.objects.filter(user=user, status="ACTIVE").aggregate(total=Sum("amount"))["total"]
            or Decimal("0.00")
        )
        total_earned = Decimal("0.00")
        now = timezone.now()
        investments_data = []
        for inv in all_investments:
            total_earned += inv.calculate_accumulated_profit() or Decimal("0.00")
            investments_data.append(
                {
                    "id": inv.id,
                    "plan_name": inv.plan.name if inv.plan else "Investment Plan",
                    "amount": float(inv.amount),
                    "daily_profit_percentage": float(inv.daily_profit_percentage),
                    "duration_days": inv.duration_days,
                    "start_date": inv.start_date.isoformat() if inv.start_date else None,
                    "expires_at": inv.end_date.isoformat() if inv.end_date else None,
                    "expires_at_display": inv.end_date.strftime("%b-%d-%Y %I:%M:%S %p") if inv.end_date else None,
                    "status": inv.status,
                    "is_expired": inv.status != "ACTIVE" or bool(inv.end_date and now >= inv.end_date),
                }
            )
        withdrew_total = (
            WithdrawalRequest.objects.filter(user=user, status="APPROVED").aggregate(total=Sum("amount"))["total"]
            or Decimal("0.00")
        )
        holder, bal_field = _get_balance_holder(user)
        balance = Decimal(str(getattr(holder, bal_field, 0) or 0))
        return Response(
            {
                "username": user.username,
                "deposited": float(total_deposit),
                "total_deposit": float(total_deposit),
                "active_investment": float(active_investment_total),
                "active_investments": float(active_investment_total),
                "earned": float(total_earned),
                "total_earned": float(total_earned),
                "withdrew_total": float(withdrew_total),
                "balance": float(max(Decimal("0.00"), balance)),
                "ref_bonus": float(getattr(user, "referral_bonus_earned", 0.00) or 0.00),
                "investments": investments_data,
            },
            status=status.HTTP_200_OK,
        )


class UserInvestPlanView(generics.GenericAPIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        plan_id = request.data.get("plan_id")
        payment_method = str(request.data.get("payment_method", "")).strip()
        try:
            amount = Decimal(str(request.data.get("amount", 0)))
        except (ValueError, TypeError):
            return Response({"error": "Invalid investment amount."}, status=status.HTTP_400_BAD_REQUEST)

        if amount <= 0:
            return Response({"error": "Invalid investment amount."}, status=status.HTTP_400_BAD_REQUEST)
        plan = InvestmentPlan.objects.filter(id=plan_id).first()
        if not plan:
            return Response({"error": "Investment plan not found."}, status=status.HTTP_404_NOT_FOUND)
        if amount < plan.min_deposit or (plan.max_deposit and amount > plan.max_deposit):
            return Response({"error": "Amount is outside plan limits."}, status=status.HTTP_400_BAD_REQUEST)

        if payment_method == "Account Balance":
            with transaction.atomic():
                user = User.objects.select_for_update().get(pk=request.user.pk)
                holder, bal_field = _get_balance_holder(user)
                current = Decimal(str(getattr(holder, bal_field, 0) or 0))
                if current < amount:
                    return Response({"error": "Insufficient account balance."}, status=status.HTTP_400_BAD_REQUEST)
                setattr(holder, bal_field, (current - amount).quantize(Decimal("0.01")))
                holder.save()

                active_investment = ActiveInvestment.objects.create(
                    user=user,
                    plan=plan,
                    amount=amount,
                    daily_profit_percentage=plan.daily_profit,
                    duration_days=plan.duration_days,
                    status="ACTIVE",
                )
                Transaction.objects.create(
                    user=user,
                    transaction_type="INVESTMENT",
                    amount=amount,
                    payment_method="Account Balance",
                    status="APPROVED",
                )
            return Response(
                {
                    "success": True,
                    "message": "Plan activated successfully!",
                    "active_investment_id": active_investment.id,
                    "new_balance": str(getattr(holder, bal_field)),
                },
                status=status.HTTP_201_CREATED,
            )

        unique_tx_id = f"TX-{uuid.uuid4().hex[:10].upper()}"
        gateway = payment_method or "Crypto Deposit"
        Deposit.objects.create(
            user=request.user,
            plan=plan,
            gateway=gateway,
            amount=amount,
            transaction_id=unique_tx_id,
            status="PENDING",
        )
        Transaction.objects.create(
            user=request.user,
            transaction_type="INVESTMENT",
            amount=amount,
            payment_method=gateway,
            transaction_id=unique_tx_id,
            status="PENDING",
        )
        return Response(
            {
                "success": True,
                "message": "Investment order initialized. Please complete your deposit.",
                "transaction_id": unique_tx_id,
                "pending": True,
            },
            status=status.HTTP_201_CREATED,
        )


class UserProcessingsListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        gateways = ProcessingGateway.objects.filter(status="ON").order_by("id")
        return Response(
            [
                {
                    "id": g.id,
                    "name": g.name,
                    "code": g.code,
                    "status": g.status,
                    "wallet_address": g.wallet_address or "",
                    "instructions": g.instructions or "",
                    "min_deposit": str(g.min_deposit),
                    "max_deposit": str(g.max_deposit),
                    "min_withdraw": str(g.min_withdraw),
                    "max_withdraw": str(g.max_withdraw),
                }
                for g in gateways
            ],
            status=status.HTTP_200_OK,
        )