from decimal import Decimal
import logging
import traceback
import uuid

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Sum
from django.db.models.deletion import ProtectedError
from django.utils import timezone
from rest_framework import generics, permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from backy.notifications import send_user_email
from .models import (
    ActiveInvestment,
    Deposit,
    InvestmentPlan,
    ProcessingGateway,
    SystemSetting,
    Transaction,
    WithdrawalRequest,
)
from .serializers import WithdrawalRequestSerializer

User = get_user_model()
logger = logging.getLogger(__name__)


def _to_aware(dt):
    if dt is None:
        return None
    if timezone.is_naive(dt):
        return timezone.make_aware(dt, timezone.get_current_timezone())
    return dt


def _get_balance_holder(user):
    if hasattr(user, "balance"):
        return user, "balance"
    profile = getattr(user, "profile", None)
    if profile is not None and hasattr(profile, "balance"):
        return profile, "balance"
    return user, "balance"


class IsAdminUser(permissions.BasePermission):
    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and (request.user.is_staff or request.user.is_superuser)
        )


class AdminUserListView(generics.ListAPIView):
    queryset = User.objects.all().order_by("-date_joined")
    permission_classes = [IsAdminUser]

    def list(self, request, *args, **kwargs):
        data = []
        for u in self.get_queryset():
            profile = getattr(u, "profile", u)
            total_deposit = (
                u.deposits.filter(status="APPROVED").aggregate(Sum("amount"))["amount__sum"]
                or Decimal("0.00")
            )
            active_deposit = (
                u.deposits.filter(status="PENDING").aggregate(Sum("amount"))["amount__sum"]
                or Decimal("0.00")
            )
            is_blacklisted = bool(getattr(u, "is_blacklisted", False))
            data.append(
                {
                    "id": u.id,
                    "username": u.username,
                    "email": u.email,
                    "full_name": f"{u.first_name} {u.last_name}".strip(),
                    "status": "blacklisted"
                    if is_blacklisted
                    else ("active" if u.is_active else "disabled"),
                    "is_active": u.is_active,
                    "is_staff": u.is_staff,
                    "balance": float(getattr(u, "balance", 0.00) or 0.00),
                    "total_deposit": float(total_deposit),
                    "active_deposit": float(active_deposit),
                    "is_blacklisted": is_blacklisted,
                    "blacklisted": is_blacklisted,
                    "date_joined": u.date_joined.strftime("%Y-%m-%d %H:%M") if u.date_joined else "",
                    "registeredAt": u.date_joined.strftime("%Y-%m-%d %H:%M") if u.date_joined else "",
                    "phone_number": getattr(u, "phone_number", "") or "",
                    "btc_address": getattr(profile, "btc_address", "") or "",
                    "usdt_trc20": getattr(profile, "usdt_trc20", "") or "",
                    "usdt_erc20": getattr(profile, "usdt_erc20", "") or "",
                    "eth_address": getattr(profile, "eth_address", "") or "",
                    "bnb_address": getattr(profile, "bnb_address", "") or "",
                    "admin_note": getattr(profile, "admin_note", "") or "",
                }
            )
        return Response(data)

    def post(self, request, *args, **kwargs):
        data = request.data or {}
        username = str(data.get("username") or "").strip()
        email = str(data.get("email") or "").strip()
        full_name = str(data.get("full_name") or data.get("fullName") or "").strip()
        country = str(data.get("country") or "").strip()
        raw_status = str(data.get("status") or "active").strip().lower()

        if not username or not email:
            return Response(
                {"error": "username and email are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if User.objects.filter(username__iexact=username).exists():
            return Response({"error": "Username already taken."}, status=status.HTTP_400_BAD_REQUEST)
        if User.objects.filter(email__iexact=email).exists():
            return Response({"error": "Email already registered."}, status=status.HTTP_400_BAD_REQUEST)

        parts = full_name.split(" ", 1)
        temp_password = uuid.uuid4().hex[:16]
        user = User.objects.create_user(
            username=username,
            email=email,
            password=temp_password,
            first_name=parts[0],
            last_name=parts[1] if len(parts) > 1 else "",
            is_active=raw_status not in ("disabled", "suspended", "blacklisted"),
        )
        if hasattr(user, "country") and country:
            user.country = country
            user.save(update_fields=["country"])

        return Response(
            {
                "id": user.id,
                "username": user.username,
                "email": user.email,
                "full_name": full_name,
                "status": "active" if user.is_active else "disabled",
                "balance": float(getattr(user, "balance", 0.00) or 0.00),
            },
            status=status.HTTP_201_CREATED,
        )


class AdminUserDetailView(APIView):
    permission_classes = [IsAdminUser]

    def put(self, request, pk, format=None):
        return self._update_user(request, pk)

    def patch(self, request, pk, format=None):
        return self._update_user(request, pk)

    def delete(self, request, pk, format=None):
        try:
            target_user = User.objects.get(pk=pk)
            if target_user == request.user:
                return Response(
                    {"success": False, "error": "You cannot delete your own admin account."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if target_user.is_superuser and not request.user.is_superuser:
                return Response(
                    {"success": False, "error": "Only a superuser can delete another superuser."},
                    status=status.HTTP_403_FORBIDDEN,
                )
            username = target_user.username
            target_user.delete()
            return Response(
                {"success": True, "message": f"User {username} deleted successfully!"},
                status=status.HTTP_200_OK,
            )
        except User.DoesNotExist:
            return Response({"success": False, "error": "User not found"}, status=status.HTTP_404_NOT_FOUND)
        except ProtectedError:
            return Response(
                {
                    "success": False,
                    "error": "Cannot delete user because they have protected records. Disable the account instead.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

    def _update_user(self, request, pk):
        data = request.data or {}
        action = str(data.get("action") or "").strip().lower()

        try:
            with transaction.atomic():
                user = User.objects.select_for_update().get(pk=pk)
                holder, bal_field = _get_balance_holder(user)
                current_balance = Decimal(str(getattr(holder, bal_field, 0) or 0))

                if action == "add_funds":
                    raw_delta = data.get("balance_delta")
                    if raw_delta is None:
                        raw_delta = data.get("amount", "0")
                    delta = Decimal(str(raw_delta))
                    if delta <= 0:
                        return Response(
                            {"error": "Amount must be greater than zero."},
                            status=status.HTTP_400_BAD_REQUEST,
                        )
                    setattr(holder, bal_field, (current_balance + delta).quantize(Decimal("0.01")))
                    holder.save()
                    Transaction.objects.create(
                        user=user,
                        transaction_type="ADMIN_ADJUSTMENT",
                        amount=delta,
                        status="APPROVED",
                        note=str(data.get("note") or data.get("reason") or ""),
                    )
                    return Response({"success": True, "balance": float(getattr(holder, bal_field))})

                if action == "apply_penalty":
                    raw_penalty = data.get("penalty_delta")
                    if raw_penalty is None:
                        raw_penalty = data.get("amount", "0")
                    penalty = Decimal(str(raw_penalty))
                    if penalty <= 0:
                        return Response(
                            {"error": "Penalty amount must be greater than zero."},
                            status=status.HTTP_400_BAD_REQUEST,
                        )
                    setattr(
                        holder,
                        bal_field,
                        max(Decimal("0.00"), (current_balance - penalty).quantize(Decimal("0.01"))),
                    )
                    holder.save()
                    Transaction.objects.create(
                        user=user,
                        transaction_type="PENALTY",
                        amount=penalty,
                        status="APPROVED",
                        note=str(data.get("reason") or data.get("note") or ""),
                    )
                    return Response({"success": True, "balance": float(getattr(holder, bal_field))})

                if "username" in data and data["username"] is not None:
                    user.username = str(data["username"]).strip()
                if "email" in data and data["email"] is not None:
                    user.email = str(data["email"]).strip()

                if "full_name" in data and data["full_name"] is not None:
                    parts = str(data["full_name"]).strip().split(" ", 1)
                    user.first_name = parts[0]
                    user.last_name = parts[1] if len(parts) > 1 else ""

                if "status" in data:
                    status_val = str(data["status"]).lower()
                    if status_val == "blacklisted":
                        if hasattr(user, "is_blacklisted"):
                            user.is_blacklisted = True
                        user.is_active = False
                    else:
                        user.is_active = status_val in ("active", "true", "1", "enabled")
                        if hasattr(user, "is_blacklisted") and status_val == "active":
                            user.is_blacklisted = False

                if "is_blacklisted" in data or "blacklisted" in data:
                    flag = bool(data.get("is_blacklisted", data.get("blacklisted")))
                    if hasattr(user, "is_blacklisted"):
                        user.is_blacklisted = flag
                    user.is_active = not flag

                profile = getattr(user, "profile", None)
                wallet_fields = [
                    "btc_address",
                    "usdt_trc20",
                    "usdt_erc20",
                    "eth_address",
                    "bnb_address",
                    "admin_note",
                ]
                profile_dirty = False
                for field in wallet_fields:
                    if field in data:
                        if hasattr(user, field):
                            setattr(user, field, data[field])
                        if profile is not None and hasattr(profile, field):
                            setattr(profile, field, data[field])
                            profile_dirty = True
                if profile_dirty and profile is not None:
                    profile.save()

                password = data.get("new_password") or data.get("password") or data.get("temp_password")
                if password and str(password).strip():
                    user.set_password(str(password).strip())

                user.save()
                return Response({"success": True, "message": "User updated successfully!"}, status=status.HTTP_200_OK)
        except User.DoesNotExist:
            return Response({"error": "User not found"}, status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            return Response({"success": False, "error": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class AdminCreditUserBalanceView(generics.GenericAPIView):
    permission_classes = [IsAdminUser]

    def post(self, request, *args, **kwargs):
        email = request.data.get("email")
        try:
            amount = Decimal(str(request.data.get("amount", "0")))
        except (ValueError, TypeError):
            return Response({"error": "Invalid amount format"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            with transaction.atomic():
                user = User.objects.select_for_update().get(email=email)
                holder, bal_field = _get_balance_holder(user)
                current = Decimal(str(getattr(holder, bal_field, 0) or 0))
                setattr(holder, bal_field, (current + amount).quantize(Decimal("0.01")))
                holder.save()
                Transaction.objects.create(
                    user=user,
                    transaction_type="DEPOSIT",
                    amount=amount,
                    status="APPROVED",
                )
            return Response({"message": f"Successfully credited ${amount:.2f} to {user.email}"})
        except User.DoesNotExist:
            return Response({"error": "User with this email not found"}, status=status.HTTP_404_NOT_FOUND)


class AdminTransactionListView(generics.ListAPIView):
    queryset = Transaction.objects.select_related("user").all().order_by("-created_at")
    permission_classes = [IsAdminUser]

    def list(self, request, *args, **kwargs):
        data = [
            {
                "id": t.id,
                "username": t.user.username if t.user else "Unknown",
                "email": t.user.email if t.user else "",
                "type": t.transaction_type,
                "amount": float(t.amount),
                "status": t.status,
                "created_at": t.created_at,
            }
            for t in self.get_queryset()
        ]
        return Response(data)


class AdminWithdrawalListView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request, *args, **kwargs):
        withdrawals = (
            WithdrawalRequest.objects.select_related("user")
            .filter(status__iexact="PENDING")
            .order_by("-created_at")
        )
        serializer = WithdrawalRequestSerializer(withdrawals, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)


class AdminProcessWithdrawalView(generics.GenericAPIView):
    permission_classes = [IsAdminUser]

    def post(self, request, pk, *args, **kwargs):
        action = str(request.data.get("action") or "").strip().lower()
        if action not in ("approve", "reject"):
            return Response({"error": "Invalid action."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            with transaction.atomic():
                withdrawal = (
                    WithdrawalRequest.objects.select_for_update(of=("self",))
                    .select_related("user")
                    .get(pk=pk)
                )
                if withdrawal.status != "PENDING":
                    return Response(
                        {"error": f"Withdrawal is already {withdrawal.status.lower()}."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                user = withdrawal.user
                if action == "approve":
                    withdrawal.status = "APPROVED"
                else:
                    withdrawal.status = "REJECTED"
                    holder, bal_field = _get_balance_holder(user)
                    current = Decimal(str(getattr(holder, bal_field, 0) or 0))
                    setattr(holder, bal_field, (current + withdrawal.amount).quantize(Decimal("0.01")))
                    holder.save()
                withdrawal.save(update_fields=["status"])

                Transaction.objects.filter(
                    user=user,
                    transaction_type="WITHDRAWAL",
                    amount=withdrawal.amount,
                    status="PENDING",
                ).update(status=withdrawal.status)

            try:
                if user and user.email:
                    amt_display = f"{Decimal(str(withdrawal.amount)):,.2f}"
                    send_user_email(
                        to_email=user.email,
                        subject=f"Withdrawal {'Confirmed' if action == 'approve' else 'Update'} (#{withdrawal.id})",
                        message=(
                            f"Hi {user.username},\n\n"
                            f"Your withdrawal (#{withdrawal.id}) of ${amt_display} via {withdrawal.method} "
                            f"is now {withdrawal.status}."
                        ),
                    )
            except Exception:
                logger.exception("Withdrawal email failed for withdrawal #%s", withdrawal.id)
            return Response({"success": True, "message": f"Withdrawal successfully {action}d"})
        except WithdrawalRequest.DoesNotExist:
            return Response({"error": "Withdrawal request not found"}, status=status.HTTP_404_NOT_FOUND)


class AdminSystemSettingsView(generics.GenericAPIView):
    permission_classes = [IsAdminUser]

    def get(self, request, *args, **kwargs):
        setting = SystemSetting.load()
        return Response({"platform_name": setting.platform_name})

    def put(self, request, *args, **kwargs):
        return self.update_settings(request)

    def patch(self, request, *args, **kwargs):
        return self.update_settings(request)

    def update_settings(self, request):
        setting = SystemSetting.load()
        platform_name = request.data.get("platform_name")
        if platform_name and str(platform_name).strip():
            setting.platform_name = str(platform_name).strip()
            setting.save()
            return Response(
                {
                    "success": True,
                    "message": "System settings updated successfully",
                    "platform_name": setting.platform_name,
                },
                status=status.HTTP_200_OK,
            )
        return Response({"error": "platform_name field is required"}, status=status.HTTP_400_BAD_REQUEST)


class AdminAnalyticsView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request, *args, **kwargs):
        total_users = User.objects.count()
        total_deposits_amount = (
            Deposit.objects.filter(status="APPROVED").aggregate(total=Sum("amount"))["total"]
            or Decimal("0.00")
        )
        pending_deposits_qs = Deposit.objects.filter(status="PENDING")
        pending_deposits_count = pending_deposits_qs.count()
        pending_deposits_amount = (
            pending_deposits_qs.aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
        )

        total_withdrawals_amount = (
            WithdrawalRequest.objects.filter(status="APPROVED").aggregate(total=Sum("amount"))["total"]
            or Decimal("0.00")
        )
        pending_wth_qs = WithdrawalRequest.objects.filter(status="PENDING")
        pending_withdrawals_count = pending_wth_qs.count()
        pending_withdrawals_amount = (
            pending_wth_qs.aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
        )

        total_plans_count = InvestmentPlan.objects.count()
        active_plans_count = InvestmentPlan.objects.filter(is_active=True).count()
        net_platform_volume = float(total_deposits_amount) - float(total_withdrawals_amount)

        return Response(
            {
                "overview": {
                    "totalUsers": total_users,
                    "netPlatformVolume": f"{net_platform_volume:.2f}",
                    "totalPlans": total_plans_count,
                    "activePlans": active_plans_count,
                },
                "deposits": {
                    "totalApproved": f"{float(total_deposits_amount):.2f}",
                    "pendingCount": pending_deposits_count,
                    "pendingAmount": f"{float(pending_deposits_amount):.2f}",
                },
                "withdrawals": {
                    "totalApproved": f"{float(total_withdrawals_amount):.2f}",
                    "pendingCount": pending_withdrawals_count,
                    "pendingAmount": f"{float(pending_withdrawals_amount):.2f}",
                },
            },
            status=status.HTTP_200_OK,
        )


class AdminWithdrawalsView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request, *args, **kwargs):
        withdrawals = WithdrawalRequest.objects.select_related("user").order_by("-created_at")
        return Response(WithdrawalRequestSerializer(withdrawals, many=True).data, status=status.HTTP_200_OK)


class AdminProcessingsView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request, *args, **kwargs):
        gateways = ProcessingGateway.objects.all().order_by("id")
        data = [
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
        ]
        return Response(data, status=status.HTTP_200_OK)

    def post(self, request, *args, **kwargs):
        data = request.data or {}
        name = str(data.get("name") or "").strip()
        if not name:
            return Response({"error": "Gateway name is required."}, status=status.HTTP_400_BAD_REQUEST)
        code = str(data.get("code") or f"{name[:6].lower()}_{uuid.uuid4().hex[:6]}").strip()
        wallet_addr = (
            data.get("wallet_address") if "wallet_address" in data else data.get("walletAddress", "")
        )
        gateway = ProcessingGateway.objects.create(
            name=name,
            code=code,
            status=str(data.get("status", "ON")).upper(),
            wallet_address=wallet_addr or "",
            instructions=data.get("instructions", ""),
            min_deposit=data.get("min_deposit") or data.get("minDeposit") or Decimal("0.00"),
            max_deposit=data.get("max_deposit") or data.get("maxDeposit") or Decimal("0.00"),
            min_withdraw=data.get("min_withdraw") or data.get("minWithdraw") or Decimal("0.00"),
            max_withdraw=data.get("max_withdraw") or data.get("maxWithdraw") or Decimal("0.00"),
        )
        return Response(
            {
                "success": True,
                "id": gateway.id,
                "name": gateway.name,
                "code": gateway.code,
                "status": gateway.status,
                "wallet_address": gateway.wallet_address or "",
            },
            status=status.HTTP_201_CREATED,
        )

    def put(self, request, pk=None, *args, **kwargs):
        if not pk:
            return Response({"error": "Gateway ID required"}, status=status.HTTP_400_BAD_REQUEST)
        try:
            gateway = ProcessingGateway.objects.get(pk=pk)
            data = request.data or {}
            if data.get("name"):
                gateway.name = str(data["name"]).strip()
            if data.get("code"):
                gateway.code = str(data["code"]).strip()
            if "status" in data:
                gateway.status = str(data["status"]).upper()
            if "wallet_address" in data or "walletAddress" in data:
                gateway.wallet_address = (
                    data.get("wallet_address")
                    if "wallet_address" in data
                    else data.get("walletAddress")
                ) or ""
            if "instructions" in data:
                gateway.instructions = data["instructions"]
            for api_key, alt_key, attr in (
                ("min_deposit", "minDeposit", "min_deposit"),
                ("max_deposit", "maxDeposit", "max_deposit"),
                ("min_withdraw", "minWithdraw", "min_withdraw"),
                ("max_withdraw", "maxWithdraw", "max_withdraw"),
            ):
                val = data.get(api_key) if data.get(api_key) is not None else data.get(alt_key)
                if val is not None and str(val).strip() != "":
                    setattr(gateway, attr, Decimal(str(val)))
            gateway.save()
            return Response(
                {
                    "success": True,
                    "id": gateway.id,
                    "name": gateway.name,
                    "code": gateway.code,
                    "status": gateway.status,
                    "wallet_address": gateway.wallet_address or "",
                },
                status=status.HTTP_200_OK,
            )
        except ProcessingGateway.DoesNotExist:
            return Response({"error": f"Gateway with ID {pk} not found"}, status=status.HTTP_404_NOT_FOUND)


class AdminInvestmentPlanListView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request, format=None):
        plans = InvestmentPlan.objects.all().order_by("id")
        return Response(
            [
                {
                    "id": p.id,
                    "name": p.name,
                    "min_deposit": str(p.min_deposit),
                    "max_deposit": str(p.max_deposit),
                    "daily_profit": str(p.daily_profit),
                    "duration_days": p.duration_days,
                    "is_active": p.is_active,
                    "status": "Active" if p.is_active else "Disabled",
                }
                for p in plans
            ],
            status=status.HTTP_200_OK,
        )

    def post(self, request, format=None):
        try:
            data = request.data or {}
            plan = InvestmentPlan.objects.create(
                name=str(data.get("name") or "").strip(),
                min_deposit=Decimal(str(data.get("min_deposit") or data.get("min_amount") or "100.00")),
                max_deposit=Decimal(str(data.get("max_deposit") or data.get("max_amount") or "10000.00")),
                daily_profit=Decimal(str(data.get("daily_profit") or data.get("profit_percent") or "4.00")),
                duration_days=int(data.get("duration_days", 3)),
                is_active=bool(data.get("is_active", True)),
            )
            return Response({"success": True, "id": plan.id}, status=status.HTTP_201_CREATED)
        except Exception as e:
            return Response(
                {"success": False, "error": str(e), "traceback": traceback.format_exc()},
                status=status.HTTP_400_BAD_REQUEST,
            )


class AdminInvestmentPlanDetailView(APIView):
    permission_classes = [IsAdminUser]

    def put(self, request, pk, format=None):
        try:
            plan = InvestmentPlan.objects.get(pk=pk)
            data = request.data or {}
            if "name" in data:
                plan.name = data["name"]
            if "min_deposit" in data or "min_amount" in data:
                plan.min_deposit = Decimal(str(data.get("min_deposit") or data.get("min_amount")))
            if "max_deposit" in data or "max_amount" in data:
                plan.max_deposit = Decimal(str(data.get("max_deposit") or data.get("max_amount")))
            if "daily_profit" in data or "profit_percent" in data:
                plan.daily_profit = Decimal(str(data.get("daily_profit") or data.get("profit_percent")))
            if "duration_days" in data:
                plan.duration_days = int(data["duration_days"])
            if "is_active" in data:
                plan.is_active = bool(data["is_active"])
            elif "status" in data:
                plan.is_active = str(data["status"]).lower() in ("active", "true", "1")
            plan.save()
            return Response({"success": True, "message": "Investment plan updated successfully!"}, status=status.HTTP_200_OK)
        except InvestmentPlan.DoesNotExist:
            return Response({"error": "Investment plan not found"}, status=status.HTTP_404_NOT_FOUND)

    def delete(self, request, pk, format=None):
        try:
            InvestmentPlan.objects.get(pk=pk).delete()
            return Response({"success": True, "message": "Plan deleted successfully"}, status=status.HTTP_200_OK)
        except InvestmentPlan.DoesNotExist:
            return Response({"error": "Investment plan not found"}, status=status.HTTP_404_NOT_FOUND)


class AdminDepositsView(generics.GenericAPIView):
    permission_classes = [IsAdminUser]
    queryset = Deposit.objects.select_related("user", "plan").all()

    def get(self, request, *args, **kwargs):
        deposits = self.get_queryset()
        user_id = request.query_params.get("user_id")
        status_param = request.query_params.get("status")
        if user_id:
            deposits = deposits.filter(user_id=user_id)
        if status_param:
            deposits = deposits.filter(status__iexact=status_param.strip())

        data = [
            {
                "id": d.id,
                "username": d.user.username if d.user else "Unknown",
                "user_email": d.user.email if d.user else "",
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
        ]
        return Response(data, status=status.HTTP_200_OK)

    def post(self, request, pk=None, *args, **kwargs):
        deposit_id = request.data.get("deposit_id") or pk
        action = str(request.data.get("action") or "").strip().lower()
        if not deposit_id or action not in ("approve", "reject"):
            return Response(
                {"error": "deposit_id and valid action are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            with transaction.atomic():
                dep = (
                    Deposit.objects.select_for_update(of=("self",))
                    .select_related("user", "plan")
                    .get(pk=deposit_id)
                )
                if dep.status == "APPROVED":
                    return Response({"success": True, "message": f"Deposit #{dep.id} was already approved."})
                if dep.status == "REJECTED":
                    return Response(
                        {"error": f"Deposit #{dep.id} was already rejected."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                if action == "approve":
                    dep.status = "APPROVED"
                    dep.save(update_fields=["status", "updated_at"])
                    if dep.plan is not None:
                        ActiveInvestment.objects.create(
                            user=dep.user,
                            plan=dep.plan,
                            amount=dep.amount,
                            daily_profit_percentage=dep.plan.daily_profit,
                            duration_days=dep.plan.duration_days,
                            status="ACTIVE",
                        )
                        Transaction.objects.get_or_create(
                            transaction_id=f"INV-{dep.transaction_id or dep.id}",
                            defaults={
                                "user": dep.user,
                                "transaction_type": "INVESTMENT",
                                "amount": dep.amount,
                                "payment_method": dep.gateway,
                                "status": "APPROVED",
                            },
                        )
                    else:
                        locked_user = User.objects.select_for_update().get(pk=dep.user_id)
                        holder, bal_field = _get_balance_holder(locked_user)
                        current = Decimal(str(getattr(holder, bal_field, 0) or 0))
                        setattr(
                            holder,
                            bal_field,
                            (current + Decimal(str(dep.amount))).quantize(Decimal("0.01")),
                        )
                        holder.save()
                        Transaction.objects.get_or_create(
                            transaction_id=f"DEP-{dep.transaction_id or dep.id}",
                            defaults={
                                "user": locked_user,
                                "transaction_type": "DEPOSIT",
                                "amount": dep.amount,
                                "payment_method": dep.gateway,
                                "status": "APPROVED",
                            },
                        )
                else:
                    dep.status = "REJECTED"
                    dep.save(update_fields=["status", "updated_at"])
                    if dep.transaction_id:
                        Transaction.objects.filter(transaction_id=dep.transaction_id).update(status="REJECTED")

            try:
                if dep.user and dep.user.email:
                    amt_display = f"{Decimal(str(dep.amount)):,.2f}"
                    tx_ref = dep.transaction_id or f"DEP-{dep.id}"
                    send_user_email(
                        to_email=dep.user.email,
                        subject=f"Deposit {'Confirmed' if action == 'approve' else 'Update'} - {tx_ref}",
                        message=f"Hi {dep.user.username},\n\nDeposit {tx_ref} (${amt_display}) is now {dep.status}.",
                    )
            except Exception:
                logger.exception("Deposit email failed for deposit #%s", dep.id)

            return Response({"success": True, "message": f"Deposit #{dep.id} {action}d."})
        except Deposit.DoesNotExist:
            return Response({"error": "Deposit record not found."}, status=status.HTTP_404_NOT_FOUND)
        except Exception as exc:
            logger.exception("Error processing deposit #%s", deposit_id)
            return Response(
                {"error": f"Failed to process deposit: {exc}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class AdminWithdrawalDetailView(generics.RetrieveAPIView):
    queryset = WithdrawalRequest.objects.select_related("user").all()
    serializer_class = WithdrawalRequestSerializer
    permission_classes = [IsAdminUser]
    lookup_field = "pk"


class AdminExpiringDepositsView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request, format=None):
        now = timezone.now()
        overdue_qs = ActiveInvestment.objects.select_related("user", "plan").filter(
            status="ACTIVE",
            is_completed=False,
            end_date__isnull=False,
        )
        for inv in overdue_qs:
            end_dt = _to_aware(inv.end_date)
            if end_dt and now >= end_dt:
                try:
                    inv.check_and_update_expiry()
                except Exception as exc:
                    logger.exception("Failed settling expired investment #%s: %s", inv.id, exc)

        investments_qs = (
            ActiveInvestment.objects.select_related("user", "plan")
            .filter(status__in=["ACTIVE", "COMPLETED"])
            .order_by("end_date")
        )
        data = []
        for inv in investments_qs:
            start_dt = _to_aware(inv.start_date)
            end_dt = _to_aware(inv.end_date)
            data.append(
                {
                    "id": inv.id,
                    "username": inv.user.username if inv.user else "Unknown",
                    "plan_name": inv.plan.name if inv.plan else "Investment Plan",
                    "amount": str(inv.amount or 0),
                    "duration_days": inv.duration_days,
                    "start_date": start_dt.strftime("%Y-%m-%d %H:%M") if start_dt else None,
                    "expires_at": end_dt.strftime("%b-%d-%Y %I:%M:%S %p") if end_dt else None,
                    "status": inv.status,
                    "is_expired": bool(end_dt and now >= end_dt),
                }
            )
        return Response(data, status=status.HTTP_200_OK)


class AdminReleaseInvestmentView(APIView):
    permission_classes = [IsAdminUser]

    def post(self, request, pk, *args, **kwargs):
        inv = ActiveInvestment.objects.filter(pk=pk).first()
        if not inv:
            return Response({"error": "Investment not found."}, status=status.HTTP_404_NOT_FOUND)
        if inv.end_date and timezone.now() < _to_aware(inv.end_date):
            return Response(
                {"error": "Investment has not reached expiration time yet."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        inv.check_and_update_expiry()
        return Response({"success": True, "status": inv.status}, status=status.HTTP_200_OK)