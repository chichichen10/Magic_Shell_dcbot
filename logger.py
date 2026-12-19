import logging
import datetime
import os
from pathlib import Path
from pytz import timezone

from api_usage import correct_legacy_cost_logs


# Correct historical entries before opening append-mode log handlers.
correct_legacy_cost_logs(Path("log"))


class logger:
    def __init__(self, name: str = "bot"):
        self.logger = logging.getLogger(name)
        self.name = name
        self.token_logger = logging.getLogger("api_usage")
        if not self.token_logger.handlers:
            handler = logging.FileHandler("log/token.log", mode="a", encoding="utf-8")
            handler.setFormatter(logging.Formatter(self.FORMAT, self.datefmt))
            self.token_logger.addHandler(handler)

    tz = datetime.timezone(datetime.timedelta(hours=+8))

    def timetz(*args):
        return datetime.datetime.now(timezone("Asia/Taipei")).timetuple()

    logging.Formatter.converter = timetz
    FORMAT = "%(asctime)s %(levelname)6s %(name)15s: %(message)s"
    datefmt = "%Y-%m-%d %H:%M:%S"
    os.makedirs(
        "log/"
        + str(datetime.datetime.now(tz).year)
        + "/"
        + str(datetime.datetime.now(tz).month).zfill(2),
        exist_ok=True,
    )
    handlers = [
        logging.FileHandler(
            "log/"
            + str(datetime.datetime.now(tz).year)
            + "/"
            + str(datetime.datetime.now(tz).month).zfill(2)
            + "/"
            + str(datetime.datetime.now(tz).date())
            + ".log",
            mode="a",
        ),
        # logging.StreamHandler(sys.stdout)
    ]
    logging.basicConfig(
        level=logging.INFO, format=FORMAT, handlers=handlers, datefmt=datefmt
    )
    # logging.getLogger('quart.app').handlers.clear()
    # logging.getLogger('quart.app').addHandler(logging.FileHandler(
    #         'log/' + str(datetime.datetime.now(tz).year) + '/' +
    #         str(datetime.datetime.now(tz).month).zfill(2) + '/' +
    #         str(datetime.datetime.now(tz).date()) + '.log',
    #         mode='a'))

    def info(self, msg):
        self.logger.info(msg)
        # print('[INFO] ' + msg)

    def warn(self, msg):
        self.logger.warning(msg)
        # print('[WARNING] ' + msg)

    def err(self, msg):
        self.logger.error(msg)
        # print('[ERROR]' + msg)

    def get_handler(self):
        return logging.FileHandler(
            "log/"
            + str(datetime.datetime.now(self.tz).year)
            + "/"
            + str(datetime.datetime.now(self.tz).month).zfill(2)
            + "/"
            + str(datetime.datetime.now(self.tz).date())
            + ".log",
            mode="a",
        )
