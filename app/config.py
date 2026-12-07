import os

from dotenv import load_dotenv

load_dotenv()


class Settings:
    def __init__(self, **overrides):
        env = os.getenv
        self.db_path = env("DB_PATH", "parent_connect.db")
        self.dry_run = env("DRY_RUN", "1") == "1"
        self.university_name = env("UNIVERSITY_NAME", "University")
        self.country_code = env("DEFAULT_COUNTRY_CODE", "91")
        self.attendance_warning = float(env("ATTENDANCE_WARNING_PERCENT", "75"))
        self.pass_percent = float(env("PASS_PERCENT", "40"))

        self.phone_number_id = env("WA_PHONE_NUMBER_ID", "")
        self.access_token = env("WA_ACCESS_TOKEN", "")
        self.api_version = env("WA_API_VERSION", "v23.0")
        self.verify_token = env("WA_VERIFY_TOKEN", "")
        self.app_secret = env("WA_APP_SECRET", "")
        self.results_template = env("WA_RESULTS_TEMPLATE", "results_published")
        self.template_lang = env("WA_TEMPLATE_LANG", "en")

        for key, value in overrides.items():
            if not hasattr(self, key):
                raise AttributeError(f"Unknown setting: {key}")
            setattr(self, key, value)
