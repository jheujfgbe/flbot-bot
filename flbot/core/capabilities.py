"""Что бот способен выполнить сам.

Каждая группа заданий имеет уровень риска. Он отсекает заведомо неподъёмное ещё до
обращения к модели, а в автоматическом режиме решает, можно ли брать работу без спора.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from flbot.models import Order

RiskLevel = Literal["low", "medium", "high"]

RISK_ORDER: dict[RiskLevel, int] = {"low": 0, "medium": 1, "high": 2}


@dataclass(frozen=True)
class Capability:
    id: str
    title: str
    risk: RiskLevel
    patterns: tuple[str, ...]


# Регулярки пишутся по нормализованному тексту: маленькие буквы, «е» вместо «ё».
#
# Для «высокого риска» шаблоны должны быть точными: ложное срабатывание выбрасывает
# хороший заказ ещё до модели. Поэтому здесь нет слов, которые часто встречаются в
# заказах на разработку («сайт для фотографа», «сверстать по макету в figma»,
# «анимация при скролле», «вставить логотип») — неоднозначное решает модель.
#
# В каждой группе после русских идут английские: заказы Freelancer.com и MQL5 написаны по-английски,
# и без них правила не узнавали в них знакомой работы (владелец, 2026-12-13: все биржи наравне).
# Окно «до точки» у английских — [^.]{0,N}: нормализованный текст однострочный, заголовок и
# описание в нём слиты, и без окна «X … Y» цепляется через весь текст заказа.
CAPABILITIES: tuple[Capability, ...] = (
    # --- низкий риск ---
    Capability(
        "scripts",
        "Скрипты, парсеры, чат-боты, автоматизация",
        "low",
        (
            r"парсер|парсинг",
            r"скрипт",
            r"автоматизир",
            r"python|питон",
            r"selenium|селениум|playwright",
            r"телеграм[- ]бот|tg[- ]бот|\bбот",
            r"чат[- ]бот",
            r"\bapi\b",
            r"интеграци\w+ (с|через|c) ",
            r"формул\w* (в|для) excel",
            r"\bsql\b",
            r"регулярн\w* выражени",
            r"\b(?:web[- ]?)?scrap(?:e|er|ing)\b",
            r"\bscripts?\b(?![^.]{0,25}\b(?:video|film|movie|youtube|podcast|reel|short)\b)",
            r"\bautomat\w+",
            r"\b(?:python|django|fastapi|flask|pandas|selenium|playwright|bs4|beautiful soup)\b",
            r"\bbots?\b|chat ?bot|telegram bots?|telegram (?:mini apps?|chan+nel bot)",
            r"\bwebhooks?\b",
            r"\bvba\b|\bmacros?\b",
            r"\b(?:mysql|postgres\w*|sqlite)\b",
            r"\bregex\b|regular expressions?",
        ),
    ),
    Capability(
        "sites",
        "Сайты, лендинги, вёрстка",
        "low",
        (
            r"лендинг|landing",
            r"сайт[- ]визитк",
            r"одностраничн\w+ сайт",
            r"сверстать|верстк|вёрстк",
            r"\bhtml\b|\bcss\b",
            r"wordpress|вордпресс",
            r"тильда|tilda",
            r"исправить (сайт|верстк|вёрстк|страниц)",
            r"баг(?:ы)?\b.*(сайт|страниц|верстк|вёрстк)",
            r"перен\w+ сайт|сайт на другую платформ|миграци\w+ сайт",
            r"\bwordpress\b(?![^.]{0,20}\bplugin)|\bwix\b|\bsquarespace\b|\bshopify\b|\bwebflow\b",
            r"\b(?:build|develop|creat\w*|fix|repair|redesign|clon\w*|customiz\w*|updat\w*|speed up)\b"
            r"[^.]{0,40}\b(?:web ?sites?|landing pages?)\b"
            r"|\b(?:web ?sites?|landing pages?)\b[^.]{0,40}\b(?:build|develop|creat|fix|redesign|clon|customiz)\w*",  # noqa: E501 — длинная регулярка/формула
            r"\b(?:javascript|jquery|bootstrap|tailwind)\b|psd to html|pixel[- ]perfect|\bresponsive\b",
        ),
    ),
    Capability(
        "text",
        "Тексты, переводы, контент",
        "low",
        (
            r"стать\w",
            r"\bтекст",
            r"копирайт|рерайт",
            r"перевод",
            r"карточк\w* товар",
            r"описани\w* товар",
            r"резюме",
            r"контент[- ]план",
            r"seo[- ]текст",
            r"написа\w+ (текст|стать|пост)",
            r"пост\w* (для|в) (соцсет|соцсетях|telegram|телеграм)",
            r"\b(?:copy ?writ|proofread|ghost ?writ|content writ|rewrit)\w*|\bblog(?:ging| post|ger)?\b",
            r"\barticles?\b(?![^.]{0,25}\b(?:data|research|scientific|academic|journal)\b)",
            r"\btranslat(?:e|ion|ing)\b|\bsubtitl\w*\b",
            r"product descriptions?|\bdescriptions?\b[^.]{0,25}\bproducts?\b|\blistings?\b[^.]{0,20}\b(?:amazon|ebay|etsy)\b",  # noqa: E501 — длинная регулярка/формула
            r"\bcontent\b[^.]{0,20}\b(?:writ|writer|creation|plan|strategy)\b",
            r"\bposts?\b[^.]{0,25}\b(?:instagram|social media|linkedin|facebook)\b|\bcaptions?\b",
            r"\b(?:resume|cv)\b[^.]{0,25}\b(?:writ|updat|edit|design)\b|\bwrit\w*[^.]{0,25}\b(?:resume|cv)\b",  # noqa: E501 — длинная регулярка/формула
            r"\b(?:technical|creative|web|email|seo|sales)\b ?(?:copy|texts?|writing|content)\b",
        ),
    ),
    Capability(
        "data",
        "Данные, таблицы, выгрузки",
        "low",
        (
            r"excel|эксель|xlsx",
            r"\bcsv\b",
            r"сбор данн|собрать данн|собери данн",
            r"очистк\w* данн",
            r"таблиц\w* (данн|excel)",
            r"выгрузк",
            r"база данн",
            r"\b(?:spreadsheets?|google sheets|gsheets?)\b",
            r"\bdata\b[^.]{0,25}\b(?:entry|collect\w*|clean\w*|scrap\w*|extract\w*|min\w*|process\w*|analys\w*|merge\w*|conversion|typing)\b",  # noqa: E501 — длинная регулярка/формула
            r"\b(?:collect|clean|extract|process|scrap)\w*[^.]{0,20}\bdata\b",
            r"\bweb research\b|\bresearch\b[^.]{0,20}\b(?:list|data|excel|sheet|leads)\b",
            r"\b(?:power bi|tableau|looker studio|data studio)\b",
        ),
    ),
    Capability(
        "docs",
        "Документы, презентации, отчёты",
        "low",
        (
            r"презентац",
            r"powerpoint|pptx",
            r"docx|\bword\b",
            r"\bpdf\b",
            r"оформи\w+ (отч[е]т|документ|презентац)",
            r"коммерческое предложение",
            r"\b(?:pptx?|keynote|google slides|prezi)\b|\bpresentations?\b",
            r"\b(?:ms word|microsoft word|word doc\w*|docx?|google docs)\b",
            r"\b(?:reports?|invoices?|proposals?|certificates?)\b[^.]{0,25}\b(?:template|word|excel|pdf|powerpoint|automat\w*|generat\w*)\b",  # noqa: E501 — длинная регулярка/формула
            r"\b(?:fill\w*|generat\w*|automat\w*|convert\w*)\b[^.]{0,20}\b(?:invoices?|reports?|certificates?|pdf)\b",  # noqa: E501 — длинная регулярка/формула
        ),
    ),
    Capability(
        "design_code",
        "Баннеры, SVG, письма, оформление кодом",
        "low",
        (
            r"\bsvg\b",
            r"баннер",
            r"email[- ]рассылк|html[- ]письм|письм\w* для рассылк",
            r"оформлени\w* пост",
            r"инфографик",
            r"html email|email (?:template|newsletter)s?|\bnewsletters?\b[^.]{0,20}\b(?:html|template|design|cod)\b",  # noqa: E501 — длинная регулярка/формула
            r"\binfographics?\b",
        ),
    ),
    # --- средний риск: сложнее, дольше, нужен взгляд владельца ---
    Capability(
        "web_app",
        "Веб-приложения, магазины, личные кабинеты",
        "medium",
        (
            r"интернет[- ]магазин",
            r"многостраничн",
            r"веб[- ]приложени|web[- ]app",
            r"разработк\w+",
            r"нейросет|\bии-|\bии\b|chatgpt|llm",
            r"личный кабинет",
            r"дашборд",
            r"\bcrm\b",
            r"mini app",
            r"платежн\w* (бот|интеграц|агрегатор)",
            r"backend|фронтенд|frontend|б[е]кенд",
            r"\breact\b|django|fastapi|flask",
            r"\b(?:web applications?|e[- ]?commerce|online (?:store|shop|marketplace)|woocommerce|magento|opencart)\b",  # noqa: E501 — длинная регулярка/формула
            r"\bdashboards?\b|admin panel|\bwordpress plugin",
            r"\b(?:next\.?js|vue|angular|svelte|node\.?js|express|nestjs|laravel|php|symfony|ruby on rails|java\b|golang|rust)\b",  # noqa: E501 — длинная регулярка/формула
            r"\b(?:back[- ]?end|front[- ]?end|full[- ]?stack|rest api|graphql|microservices?)\b",
            r"\b(?:openai|gpt-?\d|langchain|artificial intelligence|machine learning|nlp|computer vision|automation)\b",  # noqa: E501 — длинная регулярка/формула
            r"\bapps?\b(?! store)",
            r"\bai\b",  # «AI Career Platform», «AI Personal Stylist App» — разработка с моделью внутри
            # «Video Editing Platform» — разработка сервиса, а не монтаж.
            r"video (?:edit\w*|product\w*|generation)\s+(?:platforms?|websites?|web ?sites?|apps?|softwares?|tools?|saas)\b",  # noqa: E501 — длинная регулярка/формула
            r"\b(?:browser extension|chrome extension|userscript|discord bot|whatsapp bot|slack bot)\b",
        ),
    ),
    Capability(
        "mobile",
        "Мобильные приложения",
        "medium",
        (
            r"мобильн\w* приложени",
            r"android[- ]приложени",
            r"приложени\w* (для|на) (ios|андроид|android)",
            r"flutter|react native",
            r"\bmobile (?:app|application)s?\b|\b(?:android|ios)\b (?:app|application)s?\b|\bapk\b|\bkotlin\b|\bxamarin\b",  # noqa: E501 — длинная регулярка/формула
        ),
    ),
    # --- высокий риск: бот не берёт ---
    Capability(
        "video",
        "Видео, аудио, 3D, анимация",
        "high",
        (
            r"\b3d\b|3d[- ]модел",
            r"blender|cinema 4d",
            r"3d[- ]рендер",
            r"(?:создани\w+|сделать|снять|отснять|смонтировать|нарезать)\s+(?:рекламн\w+\s+|промо[- ])?(?:видео|ролик|видеоролик|клип)\b",  # noqa: E501 — длинная регулярка/формула
            r"(?:видео|ролик|клип|reels|shorts)\s+(?:сделать|снять|смонтировать|нарезать)",
            r"монтаж\w*[^.\n]{0,25}(?:видео|ролик|клип|свадьб|юбиле|праздн)",
            r"(?:нарезк\w*|нарезать)[^.\n]{0,15}клип",
            r"видеомонтаж|аудиомонтаж|сведение|мастеринг",
            r"креатор",
            r"видеограф",
            r"раскадровк",
            r"анимац\w*\s+(?:персонаж\w*|2d|3d|ролик\w*|видео)",
            r"анимационн\w*[^.\n]{0,30}(?:интро|ролик|видео|заставк|2d|3d)",
            r"интро (?:для|под)|заставк[ау] (?:анимац|для видео|под)",
            r"мультипликац|мультфильм|motion[- ]design",
            r"after effects|adobe premiere|premiere pro",
            r"капкат|cap ?cut",
            r"цветокоррец",
            r"озвучк|диктор",
            # «Video Editing Platform» — это разработка сервиса, а не монтаж: не резать.
            r"video (?:edit\w*|creat\w*|product\w*|making|generation|maker)(?![^.]{0,20}\b(?:platforms?|websites?|web ?sites?|softwares?|tools?|saas|builders?)\b)",  # noqa: E501 — длинная регулярка/формула
            r"video editor|\breels?\b|youtube (?:video|shorts?|edit|intro|outro)|\bshorts? (?:video|edit)|\bmontage\b",  # noqa: E501 — длинная регулярка/формула
            r"sound design|audio (?:edit|master)|\bmixing\b[^.]{0,15}\b(?:audio|music|track)|voice[- ]?over|\bdubbing\b|\bjingle\b|music (?:product|compos)",  # noqa: E501 — длинная регулярка/формула
            r"colo(?:u)?r (?:grad|correct)|color correction|intro (?:video|animation)|logo (?:animation|reveal|intro video)|lyric video|explainer video|whiteboard|lottie",  # noqa: E501 — длинная регулярка/формула
            r"animat\w+[^.]{0,20}\b(?:video|logo|intro|character|2d|3d|gif|explainer|cartoon)\b|(?:video|logo|intro|explainer|2d|3d|gif|cartoon)\w*[^.]{0,15}\banimat\w*",  # noqa: E501 — длинная регулярка/формула
            r"unreal engine|\bue5\b|\bmaya\b|\bzbrush\b|\bc4d\b|meta ?human|photorealistic",
            r"3d render\w*|render(?:ing|s)?\b[^.]{0,15}\b(?:interior|exterior|house|building|apartment|room|product|furniture)",  # noqa: E501 — длинная регулярка/формула
            r"thumbnail|\bphoto (?:edit\w*|manipulat\w*|composite)|retouch\w*|lightroom",
        ),
    ),
    Capability(
        "design_art",
        "Художественный дизайн, иллюстрация, фирменный стиль",
        "high",
        (
            r"adobe illustrator",
            r"иллюстраци",
            r"художественн",
            r"(?:нарисов|разработ|создан|придума)\w*[^.\n]{0,25}\bлого",
            r"\bлого(?:тип)?\b[^.\n]{0,15}(?:нарисов|разработ|созда|придума|сдела)",
            r"разработ(?:ать|ка)\w*[^.\n]{0,25}фирменн\w* стиль",
            r"фирменный стиль[^.\n]{0,25}(?:разработ|созда|с нуля)",
            r"брендбук|айдентик|гайдлайн",
            r"мудборд",
            r"дизайн[- ]концепц",
            r"дизайн упаковки|упаковк\w* дизайн",
            r"стикер",
            r"маскот",
            r"персонаж\w* (?:нарисов|отрисов)",
            r"концепт[- ]арт",
            r"нарисов",
            r"рисунки?\b",
            r"аватарк",
            r"обложк\w* (?:книг|альбом)",
            r"фотошоп|photoshop|ретушь",
            # Логотип рисуют — кроме случая «поставить логотип на сайт»: это разработка.
            r"\blogo\b(?![^.]{0,25}\b(?:on|to|onto|into) (?:my|the|our|a|this|your) (?:website|web ?site|site|app|header|homepage|page)\b)",  # noqa: E501 — длинная регулярка/формула
            r"illustrat\w+|brand identity|\bbranding\b|brand guidelines|\bmascot\b",
            r"character (?:design|art)|concept art|t[- ]?shirt|\b(?:posters?|flyers?|brochures?|business cards?|packaging|invitations?|book covers?|album covers?|app icons?) (?:design|designs)\b",  # noqa: E501 — длинная регулярка/формула
            # «Вёрстка по макету в Figma» — разработка: Figma — профессия, только если в заголовке
            # не верстают. (Узор привязан к началу текста, то есть смотрит на заголовок целиком.)
            r"^(?![^.]*\b(?:в[е]рстк\w*|макет\w*|html|css|wordpress)\b)[^.]*\bfigma\b",
            r"\bui\b[/ ]?ux|\bux (?:design|research|designer)|\bui (?:design|designer)|wireframes?|graphic design|digital art|digital painting|\bartwork\b|\bartist\b",  # noqa: E501 — длинная регулярка/формула
            r"drawings?\b|painting|\bsketch\b|\bposter\b|\bflyer\b|\bbrochure\b|\bbusiness card\b",
            r"image (?:edit\w*|processing|manipulat\w*)|photo (?:manipulat\w*|composite|shoot|session)|event photograph\w*|product photograph\w*",  # noqa: E501 — длинная регулярка/формула
            r"interior design|home exterior|floor plan|album (?:cover|art)|book cover|colo(?:u)?ring (?:pages|book)",  # noqa: E501 — длинная регулярка/формула
        ),
    ),
    Capability(
        "ads",
        "Реклама, продвижение, ведение чужих кабинетов и соцсетей",
        "high",
        (
            r"настро\w+ (контекстн|рекламн|таргет|яндекс директ|google ads)",
            r"ведени\w* (?:рекламн\w* )?(?:кампани|кабинет)",
            r"таргетолог",
            r"сео[- ]продвижени|seo[- ]продвижени|настро\w+ seo",
            r"линкбилдинг",
            r"\bpbn\b",
            r"\bsmm\b",
            r"вест[ие]\s+(?:соцсет|соц. сет|канал|сообществ)",
            r"размест\w+ стать|опубликовать стать",
            # «SEO» — услуга продвижения, но не тогда, когда просят текст или сайт: «SEO Articles»,
            # «SEO-тексты» — это тексты, «SEO-friendly website» и «platform with SEO» — сайт.
            r"(?<!\bwith )(?<!\band )(?<!\bplus )\bseo\b(?![^.]{0,30}\b(?:articles?|content|writing|writer|texts?|blog|description|descriptions|copy|friendly|ready|текст\w*|стать\w*|копирайт|описани\w*|контент)\b)",  # noqa: E501 — длинная регулярка/формула
            r"search engine optimization|backlinks?|link building|seo (?:services?|specialist|expert|audit)",  # noqa: E501 — длинная регулярка/формула
            r"google ads|google adwords|facebook ads|meta ads|instagram ads|tiktok ads|\bbing ads|\bppc\b|\bsem\b|display ads|youtube ads",  # noqa: E501 — длинная регулярка/формула
            r"ads (?:campaign|management|setup|set[- ]up)|ad campaign|advertising",
            r"digital marketing|social media (?:manage\w*|market\w*)|lead generation|cold call\w*|sales funnel|email marketing|influencer|content marketing",  # noqa: E501 — длинная регулярка/формула
            r"marketing (?:campaign|strategy|specialist|manager|agency|expert|consult\w*)|growth marketing|lead gen|appointment setting|telesales|sales closer|\bcloser\b|cold (?:email|outreach)",  # noqa: E501 — длинная регулярка/формула
            r"(?:grow|boost|increase|buy|get more)\w*[^.]{0,25}\b(?:followers|subscribers|likes|views|watch hours|traffic|signups|leads)\b",  # noqa: E501 — длинная регулярка/формула
            r"youtube (?:channel|promo|monetiz\w*|subscri\w*|growth|seo)|channel (?:grow\w*|monetiz\w*)|\bpromotion\b",  # noqa: E501 — длинная регулярка/формула
            r"growth (?:specialist|expert|manager|marketer)|(?:app|channel|instagram|organ\w*) growth",
            r"clickfunnels|gohighlevel|\bghl\b|hubspot|marketer",
        ),
    ),
    Capability(
        "ongoing",
        "Ежедневная или помесячная работа вместо разовой задачи",
        "high",
        (
            r"ежедневн\w* (?:работ|формат|пост|контент|ведени|выход|публикац|находитьс)",
            r"каждый день",
            r"помесячно",
            r"вест\w+ (?:ежедневно|каждый день)",
            r"\bongoing\b|long[- ]term|full[- ]?time|part[- ]?time|permanent (?:position|role|job)|monthly (?:salary|basis|retainer)",  # noqa: E501 — длинная регулярка/формула
            r"every day|daily basis|weekly basis|virtual assistant|\binternship\b",
            r"career (?:opportunit\w*|site|page|portal|center)",
            r"(?:per|a) week|hours per week|hrs per week|\d+ hours?/?week",
            r"join (?:my|our|the) team|\bteam member\b|\bemployee\b|\bstaff\b|hire (?:me|us)\b",
            r"\bcto\b|\bcoo\b|chief (?:technology|technical|marketing|financial|operating) officer|co[- ]founder",  # noqa: E501 — длинная регулярка/формула
            r"head of (?:engineering|marketing|sales|design|product)|technical director|\bpartner\b[^.]{0,15}\b(?:commission|%|revenue share)",  # noqa: E501 — длинная регулярка/формула
        ),
    ),
    Capability(
        "manual",
        "Проверка, опросы и отзывы живого человека",
        "high",
        (
            r"ручно\w* тестировани",
            r"(?:набрать|набор) текст",
            r"пользоваться им \d+ (?:дн|недел)",
            r"ищ\w+ (?:2–?\d? ?\w+ )?(?:людей|человек) с android",
            r"тайный покупатель",
            r"участи\w+ в опрос|пройти опрос",
            r"(?:оставить|написать) отзыв",
            # «Survey App» — разработка, а не участие в опросе.
            r"manual testing|handwritten|\bsurveys?\b(?![^.]{0,15}\b(?:apps?|websites?|web ?sites?|platform|softwares?|tools?|forms?|dashboard|system|builder)\b)|(?:leave|write|post) (?:a )?(?:review|reviews|testimonial)|(?:reviews|testimonials) (?:needed|wanted)",  # noqa: E501 — длинная регулярка/формула
            r"mystery (?:shopper|shopping)|personal assistant|testing (?:my|our|the) app|use (?:my|our|the) app",  # noqa: E501 — длинная регулярка/формула
            r"recruit\w* (?:users?|testers?|participants?)|user testers?|testers? wanted|paid (?:study|research stud\w*)",  # noqa: E501 — длинная регулярка/формула
            # Расшифровка записей — на слух: бот не слышит, а с рукописного — работа живого человека.
            r"transcrib\w*",
            r"(?:test\w*|testing)\b[^.]{0,30}\bdevices\b|on [\d,]+ devices|device farm|crowdtest\w*",
        ),
    ),
    Capability(
        "offline",
        "Выезд, съёмка, звонки, работа руками",
        "high",
        (
            r"с выездом|выезд(?:н\w*)?\s+(?:на|к|заказчик|объект)",
            r"на объекте",
            r"на территории (?:заказчик|компани|офиса|объект)",
            r"съ[е]мк",
            r"обзвон|холодн\w* звонк|исходящ\w* звонки",
            r"установк\w+ (?:оборудовани|техники)",
            r"монтажник|промоутер|курьерская",
            r"услуги курьер",
            r"\bon[- ]?site\b|in[- ]person|\bin person\b|courier|delivery (?:driver|rider)|\bcleaner\b|cleaning services?|\bmover\b",  # noqa: E501 — длинная регулярка/формула
            r"moving service|plumber|electrician|handyman|technician|mechanic|installer|warehouse|factory worker|tour guide|errand",  # noqa: E501 — длинная регулярка/формула
            r"repair (?:my|the|a|your)?\s*(?:car|truck|vehicle|phone|laptop|computer|appliance|air conditioner|washing machine|fridge|engine)",  # noqa: E501 — длинная регулярка/формула
            r"(?:located|based) in|living in|local to",
        ),
    ),
    Capability(
        "licensed",
        "Проектная документация, инженерия, юриспруденция, бухгалтерия",
        "high",
        (
            r"проектн\w* документаци\w* (?:строит|для строй|раздел)",
            r"инженер[- ]проектировщик",
            r"чертеж",
            r"autocad|solidworks|компас",
            r"\bсмет",
            r"технадзор",
            r"кадастров",
            r"геодез",
            r"землеустро",
            r"дизайн[- ]проект|дизайн интерьер",
            r"юридическ\w* (?:заключени|сопровождени|иск)",
            r"бухгалтерск\w* обслужива",
            # Словами, которыми называют и самого клиента, сюда не берём: «HVAC Website» и
            # «Accountant Portfolio Website» — заказы на сайт для вентиляционщиков и бухгалтера.
            r"architect\w*|structural (?:design|engineer|calculation)|civil engineer|electrical engineering|mechanical engineer",  # noqa: E501 — длинная регулярка/формула
            r"\bplc\b|\bautocad\b|\bsolidworks\b|cad (?:design|drawing|model)|shop drawings?|quantity survey|estimator",  # noqa: E501 — длинная регулярка/формула
            r"lawyer|legal (?:advice|consult\w*|services|document)|attorney|solicitor|accounting|bookkeeping|tax (?:filing|return|advice|preparation)",  # noqa: E501 — длинная регулярка/формула
            r"chartered accountant|certified public|\bcpa\b|\bcfo\b|patent|medical (?:doctor|advice|review|consult\w*|record)|licensed (?:medical|physician|lawyer|engineer)",  # noqa: E501 — длинная регулярка/формула
            r"physician|telemedicine|diagnos\w*\b[^.]{0,20}\b(?:patient|medical|x-?ray|disease)|pharmacist|dentist|\bnurse\b|veterinar\w*|forensic|fingerprint|expert (?:report|witness|opinion)",  # noqa: E501 — длинная регулярка/формула
            r"electrical design|\bpcb\b|circuit design|embedded|firmware|microcontroller|arduino|esp32|aerospace|geotechnical",  # noqa: E501 — длинная регулярка/формула
            r"financial model|financing|\bloan\b|grant (?:writing|application)",
            r"\w+ engineering (?:analysis|calculation|report|design)|court (?:appeal|filing|document|brief)|appeal book",  # noqa: E501 — длинная регулярка/формула
        ),
    ),
    Capability(
        "trade",
        "Продажа и покупка готового, обучение и наём не из любой страны",
        "high",
        (
            r"(?:sell\w*|sale|buy\w*|purchas\w*|transfer)\b[^.]{0,20}\b(?:my|a|an|the|your|existing|ready|finished|live)\b[^.]{0,25}\b(?:apps?|websites?|source code|scripts?|bots?|accounts?|business|templates?|domain)\b",  # noqa: E501 — длинная регулярка/формула
            r"\bfor sale\b|looking to buy|want to buy|(?:apps?|accounts?|websites?) (?:for sale|wanted)",
            # «Tutor App» — разработка, а не уроки: не резать.
            r"teach me|\bteaching\b|\bmentor\w*|lessons? (?:for|in)\b|one[- ]on[- ]one",
            r"tutor\w*(?![^.]{0,20}\b(?:apps?|websites?|platform|softwares?|tools?|chat ?bots?)\b)",
            r"\bcitizens only\b|must be (?:a )?(?:us|usa|american|uk|canadian|australian) (?:citizen|resident)|residents? only|native speakers? only",  # noqa: E501 — длинная регулярка/формула
        ),
    ),
)

_COMPILED: tuple[tuple[Capability, list[re.Pattern[str]]], ...] = tuple(
    (capability, [re.compile(pattern) for pattern in capability.patterns]) for capability in CAPABILITIES
)
_COMPILED_TABLE = {capability.id: capability for capability in CAPABILITIES}


def normalize(text: str) -> str:
    """Приводит текст к виду, по которому написаны регулярки бота."""
    lowered = text.lower().replace("ё", "е")
    return re.sub(r"\s+", " ", lowered)


@dataclass(frozen=True)
class RuleAssessment:
    capabilities: tuple[str, ...]
    risk: RiskLevel
    undeliverable: bool
    in_scope: bool  # заказ совпал хотя бы с одной категорией, которую бот умеет делать
    blocker: str  # категория из-за которой заказ не берём; пусто, если берём


def rule_assess(order: Order, title_only: bool = False) -> RuleAssessment:
    """Грубая оценка заказа по ключевым словам, без модели.

    Кем является заказ, решает заголовок: «Кадастровый инженер», «Монтаж видео». Слова из
    описания сами по себе заказ не отвергают — в заказе на разработку легко встретить
    «вопросы по дизайн-проекту» или «меняет аватарку». Такие заказы помечаются как
    вне привычных категорий, и окончательно решает модель.

    title_only — знакомую работу ищем только в заголовке: так читают биржи с общей витриной на все
    профессии (Freelancer.com), где в описании чего только нет — «Координация конкурса красоты»
    упоминает Excel и проходит как работа с данными. На них описание работы не доказывает.
    """
    title = normalize(order.title)
    text = normalize(order.text)
    doable = [
        capability
        for capability, patterns in _COMPILED
        if capability.risk != "high" and any(p.search(title if title_only else text) for p in patterns)
    ]
    in_title = {
        capability.id
        for capability, patterns in _COMPILED
        if capability.risk == "high" and any(p.search(title) for p in patterns)
    }
    anywhere = {
        capability.id
        for capability, patterns in _COMPILED
        if capability.risk == "high" and any(p.search(text) for p in patterns)
    }
    in_scope = bool(doable)
    # Профессия из заголовка отвергает заказ всегда; профессия только из описания —
    # если заказ не похож на разработку или работу с данными.
    blocked = in_title | (anywhere if not in_scope else set())
    risk: RiskLevel = "medium"
    if blocked:
        risk = "high"
    elif any(capability.risk == "medium" for capability in doable):
        risk = "medium"
    elif doable:
        risk = "low"
    names = [_COMPILED_TABLE[capability_id].title for capability_id in blocked]
    return RuleAssessment(
        capabilities=tuple(capability.title for capability in doable),
        risk=risk,
        undeliverable=bool(blocked),
        in_scope=in_scope and not blocked,
        blocker=next(iter(names), ""),
    )
