from django.contrib.auth import get_user_model
from django.db.models import Sum
from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

User = get_user_model()


class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    username_field = 'email'


def _settle_user_expiries(user):
    investments = getattr(user, 'active_investments', None)
    if investments is not None:
        for inv in investments.filter(status='ACTIVE', is_completed=False):
            if hasattr(inv, 'check_and_update_expiry'):
                inv.check_and_update_expiry()


class UserSerializer(serializers.ModelSerializer):
    deposited = serializers.SerializerMethodField()
    total_deposit = serializers.SerializerMethodField()
    active_investment = serializers.SerializerMethodField()
    total_earned = serializers.SerializerMethodField()
    withdrew_total = serializers.SerializerMethodField()
    total_referrals = serializers.SerializerMethodField()
    referral_bonus_earned = serializers.DecimalField(
        max_digits=12, decimal_places=2, read_only=True, default=0.00
    )

    class Meta:
        model = User
        fields = [
            'id', 'username', 'email', 'phone_number', 'balance',
            'total_invested', 'total_earned', 'is_staff', 'is_superuser',
            'is_blacklisted', 'deposited', 'total_deposit', 'active_investment',
            'withdrew_total', 'total_referrals', 'referral_bonus_earned'
        ]

    def get_deposited(self, obj):
        total = obj.deposits.filter(status='APPROVED').aggregate(Sum('amount'))['amount__sum']
        return float(total or 0.00)

    def get_total_deposit(self, obj):
        return self.get_deposited(obj)

    def get_active_investment(self, obj):
        _settle_user_expiries(obj)
        investments = getattr(obj, 'active_investments', None)
        if investments is not None:
            total = investments.filter(status='ACTIVE').aggregate(Sum('amount'))['amount__sum']
            return float(total or 0.00)
        return 0.00

    def get_total_earned(self, obj):
        _settle_user_expiries(obj)
        investments = getattr(obj, 'active_investments', None)
        earned = 0.00
        if investments is not None:
            for inv in investments.filter(status__in=['ACTIVE', 'COMPLETED']):
                if hasattr(inv, 'calculate_accumulated_profit'):
                    profit = inv.calculate_accumulated_profit()
                    earned += float(profit or 0.00)
        return float(earned)

    def get_withdrew_total(self, obj):
        total = obj.withdrawals.filter(status='APPROVED').aggregate(Sum('amount'))['amount__sum']
        return float(total or 0.00)

    def get_total_referrals(self, obj):
        return obj.referrals.count() if hasattr(obj, 'referrals') else 0


class UserProfileSerializer(serializers.ModelSerializer):
    is_staff = serializers.BooleanField(read_only=True)
    is_superuser = serializers.BooleanField(read_only=True)
    deposited = serializers.SerializerMethodField()
    total_deposit = serializers.SerializerMethodField()
    active_investment = serializers.SerializerMethodField()
    total_earned = serializers.SerializerMethodField()
    withdrew_total = serializers.SerializerMethodField()
    total_referrals = serializers.SerializerMethodField()
    balance = serializers.SerializerMethodField()
    referral_bonus_earned = serializers.DecimalField(
        max_digits=12, decimal_places=2, read_only=True, default=0.00
    )

    class Meta:
        model = User
        fields = [
            'id', 'username', 'email', 'is_staff', 'is_superuser', 'balance',
            'deposited', 'total_deposit', 'active_investment',
            'total_earned', 'withdrew_total',
            'total_referrals', 'referral_bonus_earned',
            'btc_address', 'usdt_trc20', 'usdt_erc20', 'eth_address', 'bnb_address'
        ]

    def get_deposited(self, obj):
        total = obj.deposits.filter(status='APPROVED').aggregate(Sum('amount'))['amount__sum']
        return float(total or 0.00)

    def get_total_deposit(self, obj):
        return self.get_deposited(obj)

    def get_active_investment(self, obj):
        _settle_user_expiries(obj)
        investments = getattr(obj, 'active_investments', None)
        if investments is not None:
            total = investments.filter(status='ACTIVE').aggregate(Sum('amount'))['amount__sum']
            return float(total or 0.00)
        return 0.00

    def get_total_earned(self, obj):
        _settle_user_expiries(obj)
        investments = getattr(obj, 'active_investments', None)
        earned = 0.00
        if investments is not None:
            for inv in investments.filter(status__in=['ACTIVE', 'COMPLETED']):
                if hasattr(inv, 'calculate_accumulated_profit'):
                    profit = inv.calculate_accumulated_profit()
                    earned += float(profit or 0.00)
        return float(earned)

    def get_withdrew_total(self, obj):
        total = obj.withdrawals.filter(status='APPROVED').aggregate(Sum('amount'))['amount__sum']
        return float(total or 0.00)

    def get_total_referrals(self, obj):
        return obj.referrals.count() if hasattr(obj, 'referrals') else 0

    def get_balance(self, obj):
        return float(getattr(obj, 'balance', 0.00))


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True)

    class Meta:
        model = User
        fields = ['username', 'email', 'password', 'phone_number']

    def create(self, validated_data):
        user = User.objects.create_user(
            username=validated_data.get('username'),
            email=validated_data.get('email'),
            password=validated_data.get('password'),
            phone_number=validated_data.get('phone_number', '')
        )
        return user