import { startSSRServer } from '@crapload/client/ssr'
import AccountPage from './pages/AccountPage.vue'
import BillingPage from './pages/BillingPage.vue'
import BugsPage from './pages/BugsPage.vue'
import DashboardPage from './pages/DashboardPage.vue'
import FeaturesPage from './pages/FeaturesPage.vue'
import HomePage from './pages/HomePage.vue'
import InvitePage from './pages/InvitePage.vue'
import LoginPage from './pages/LoginPage.vue'
import NotFoundPage from './pages/NotFoundPage.vue'
import PrivacyPage from './pages/PrivacyPage.vue'
import RegisterPage from './pages/RegisterPage.vue'
import ResetPasswordPage from './pages/ResetPasswordPage.vue'
import SettingsPage from './pages/SettingsPage.vue'
import UsersPage from './pages/UsersPage.vue'

startSSRServer({
  pages: {
    HomePage,
    FeaturesPage,
    LoginPage,
    RegisterPage,
    ResetPasswordPage,
    InvitePage,
    AccountPage,
    DashboardPage,
    BillingPage,
    SettingsPage,
    UsersPage,
    BugsPage,
    PrivacyPage,
    NotFoundPage,
  },
  port: Number(process.env.SSR_PORT || 4173),
})
