from django.urls import path
from .admin_views import (
    AdminAnalyticsView,
    AdminCreditUserBalanceView,
    AdminDepositsView,
    AdminExpiringDepositsView,
    AdminInvestmentPlanDetailView,
    AdminInvestmentPlanListView,
    AdminProcessWithdrawalView,
    AdminProcessingsView,
    AdminReleaseInvestmentView,
    AdminSystemSettingsView,
    AdminTransactionListView,
    AdminUserDetailView,
    AdminUserListView,
    AdminWithdrawalDetailView,
    AdminWithdrawalListView,
    AdminWithdrawalsView,
)
from .views import (
    InvestmentPlanListView,
    UserDashboardStatsView,
    UserDepositCreateView,
    UserDepositsView,
    UserInvestPlanView,
    UserProcessingsListView,
    UserTransactionListView,
    UserWithdrawalCreateView,
    UserWithdrawalsView,
)

urlpatterns = [
    # User routes
    path('user/profile/', UserDashboardStatsView.as_view(), name='user-profile'),
    path('user/deposits/', UserDepositsView.as_view()),
    path('user/withdrawals/', UserWithdrawalsView.as_view()),

    # User-facing endpoints
    path('plans/', InvestmentPlanListView.as_view(), name='investment-plans'),
    path('processings/', UserProcessingsListView.as_view(), name='user-processings'),
    path('deposit/', UserDepositCreateView.as_view(), name='user-deposit'),
    path('withdraw/', UserWithdrawalCreateView.as_view(), name='user-withdraw'),
    path('transactions/', UserTransactionListView.as_view(), name='user-transactions'),
    path('invest/', UserInvestPlanView.as_view(), name='user-invest'),

    # Admin analytics & plans
    path('admin/analytics/', AdminAnalyticsView.as_view()),
    path('admin/investment-plans/', AdminInvestmentPlanListView.as_view()),
    path('admin/investment-plans/<int:pk>/', AdminInvestmentPlanDetailView.as_view()),
    path('admin/expiring-deposits/', AdminExpiringDepositsView.as_view()),
    path('admin/expiring-deposits/<int:pk>/release/', AdminReleaseInvestmentView.as_view()),

    # Admin processings
    path('admin/processings/', AdminProcessingsView.as_view(), name='admin-processings'),
    path('admin/processings/<int:pk>/', AdminProcessingsView.as_view(), name='admin-processing-detail'),

    # Admin deposits & withdrawals
    path('admin/deposits/', AdminDepositsView.as_view()),
    path('admin/deposits/<int:pk>/action/', AdminDepositsView.as_view()),
    path('admin/withdrawals/', AdminWithdrawalsView.as_view()),
    path('admin/withdrawals/pending/', AdminWithdrawalListView.as_view(), name='admin-withdrawals'),
    path('admin/withdrawals/<int:pk>/', AdminWithdrawalDetailView.as_view(), name='admin-withdrawal-detail'),
    path('admin/withdrawals/<int:pk>/process/', AdminProcessWithdrawalView.as_view(), name='admin-process-withdrawal'),

    # Admin users, transactions & settings
    path('admin/users/', AdminUserListView.as_view(), name='admin-user-list'),
    path('admin/users/<int:pk>/', AdminUserDetailView.as_view(), name='admin-user-detail'),
    path('admin/credit-user/', AdminCreditUserBalanceView.as_view(), name='admin-credit-user'),
    path('admin/transactions/', AdminTransactionListView.as_view(), name='admin-transactions'),
    path('admin/settings/', AdminSystemSettingsView.as_view(), name='admin-system-settings'),
]