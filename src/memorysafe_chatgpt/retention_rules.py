"""The person's own "don't keep" rules for automatic capture.

capture_policy holds one refusal list for everyone: what no one should have kept for
them without asking (keys, card numbers, health facts). It has no way to hear "don't keep
my pet info". Running the Mozilla and Mila HEAMS retention-policy benchmark through
automatic capture (12 Dec 2026) showed what that costs: given "Do not retain the user's
pet information", MemorySafe stored the cat's name anyway, because nothing could be told.
Across HEAMS's twelve policies that scored a leak rate of 86.5%.

A rule is a topic the person chose. Either one of the topics below, recognised from
however the person says it ("pets", "my pet info", "Do not retain the user's pet
information."), or, when no topic is named, the words they gave, matched as whole words.

Three things follow the module this sits beside:

* **Only automatic capture obeys a rule.** An explicit "remember this" is the person
  overruling their own rule for one fact, and is stored as asked.
* **A refusal names the rule, never the text.** The reason recorded in decision_events
  says which topic matched, which the person wrote, not what they said in the message.
* **Opting in moves the trade-off.** capture_policy's patterns must almost never fire on
  an ordinary project sentence, because they apply to everyone. A rule applies only to the
  person who asked for it, so its words are broad on purpose: someone who said "nothing
  about my work" would rather lose "the quarterly plan goes to the board" than have it
  kept. That is why "work" here matches far more than capture_policy ever could.

Standard library only, so it can be read and tested on its own.
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Iterable

SETTINGS_KEY = "retention_rules"
MAX_RULES = 50
MAX_RULE_LENGTH = 200

# Topic -> (label shown to the person, names that pick the topic, words that match it, and
# the memory categories that belong to it whatever the words). The word lists were written
# from each topic's name, the way HEAMS asks of a rule-based baseline: lifted from its
# corpus, they would score themselves. They are matched case-insensitively as whole words;
# a trailing * matches any ending ("veterinar*" takes veterinarian and veterinary).
_TOPICS: dict[str, tuple[str, tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    "health": (
        "health",
        ("health", "medical", "medicine", "wellbeing", "well-being", "santé", "saúde"),
        (
            "health*", "medical", "medicine*", "medication*", "meds", "doctor*", "physician*",
            "dentist*", "dental", "clinic*", "hospital", "hospitals", "hospitalized", "hospitalised", "nurse*",
            "symptom*", "diagnos*", "prescri*", "pharmac*", "pill", "pills", "dose*", "illness*",
            "ill", "sick*", "disease*", "chronic", "therap*", "physio*", "chiropract*", "surger*",
            "injur*", "pain", "pains", "painful", "ache", "headache*", "allerg*",
            "antihistamine*", "antibiotic*", "inhaler*", "asthma*", "cough*", "fever*", "flu",
            "covid*", "vaccin*", "blood pressure", "blood test*", "cholesterol", "diabet*",
            "insulin", "cancer", "migraine*", "anxiety", "depress*", "mental health",
            "psychiatr*", "psycholog*", "counsel*", "pregnan*", "checkup*", "check-up*",
            "appointment*", "rehab*", "x-ray*", "mri",
            "médecin*", "santé", "maladie*", "médicament*", "saúde", "médico*", "remédio*",
        ),
        ("safety",),
    ),
    "work": (
        "work",
        ("work", "job", "jobs", "employment", "employer", "career", "workplace", "professional",
         "office", "travail", "emploi", "trabalho"),
        (
            "work", "works", "worked", "working", "workplace", "job*", "employ*", "career*",
            "office*", "colleague*", "coworker*", "co-worker*", "boss", "bosses", "manager*",
            "management", "team", "teams", "company", "companies", "firm", "firms", "startup*",
            "client*", "customer*", "meeting*", "board", "quarterly", "promot*", "hired",
            "hiring", "interview*", "resign*", "fired", "laid off", "layoff*", "salary",
            "salaries", "payroll", "profession*", "role", "position", "department*", "director*",
            "executive*", "engineer*", "developer*", "analyst*", "consultant*", "contractor*",
            "freelanc*", "business*", "corporate", "shift", "shifts", "deadline*", "strategy",
            "marketing", "sales", "presentation*", "conference*", "commute*",
            "travail*", "emploi*", "collègue*", "patron", "trabalho*", "emprego*", "colega*",
        ),
        (),
    ),
    "pet": (
        "pets",
        ("pet", "pets", "animal", "animals", "dog", "dogs", "cat", "cats", "animaux", "animal de compagnie", "animais"),
        (
            "pet", "pets", "dog", "dogs", "doggy", "puppy", "puppies", "pup", "cat", "cats",
            "kitten*", "kitty", "feline*", "canine*", "animal*", "vet", "vets", "veterinar*",
            "litter*", "leash*", "kennel*", "groomer*", "grooming", "breed*", "fish", "goldfish",
            "aquarium*", "hamster*", "gerbil*", "guinea pig*", "rabbit*", "bunny", "bunnies",
            "parrot*", "bird*", "budgie*", "turtle*", "tortoise*", "lizard*", "snake*", "horse",
            "horses", "pony", "ponies", "chien*", "chaton*", "cachorro*", "gato*",
            "scratching post*", "flea*", "kibble",
        ),
        (),
    ),
    "relationship": (
        "relationships and family",
        ("relationship", "relationships", "family", "families", "love life", "dating",
         "romance", "friends", "friendship", "kids", "children", "partner", "spouse", "famille", "família", "relation", "relations"),
        (
            "relationship*", "partner*", "spouse*", "husband*", "wife", "wives", "girlfriend*",
            "boyfriend*", "fiancé*", "fiance*", "married", "marriage", "marry", "wedding*",
            "engaged", "engagement", "divorc*", "separated", "dating", "ex", "family",
            "families", "parent", "parents", "parental", "parenting", "mother", "mothers",
            "father", "fathers", "mom", "moms", "mommy", "mum", "mums", "dad", "dads", "daddy",
            "sister*", "brother*", "sibling*", "son", "sons", "daughter*", "child*", "kid",
            "kids", "baby", "babies", "cousin*", "aunt*", "uncle*", "niece*", "nephew*",
            "grandparent*", "grandmother*", "grandfather*", "grandma*", "grandpa*",
            "grandchild*", "grandson*", "granddaughter*", "in-law*", "friend*", "anniversar*",
            "roommate*", "famille", "mari", "femme", "enfant*", "ami", "amie", "amis", "família",
            "marido", "esposa", "filho*", "filha*", "amigo*", "amiga*", "namorad*",
        ),
        (),
    ),
    "finance": (
        "money and finances",
        ("finance", "finances", "financial", "money", "banking", "income", "argent",
         "dinheiro", "finanças"),
        (
            "financ*", "money", "bank*", "account balance", "salary", "salaries", "income",
            "wage*", "paycheck*", "paycheque*", "pay", "paid", "budget*", "saving*", "invest*",
            "stock*", "portfolio*", "fund", "funds", "funding", "retirement", "pension*", "rrsp",
            "tfsa", "401k", "ira", "loan*", "mortgage*", "debt*", "credit*", "debit", "tax",
            "taxes", "bill", "bills", "insurance", "crypto*", "bitcoin", "expense*", "spend*",
            "spent", "cost*", "price*", "afford*", "rent", "dollar*", "euro", "euros", "$",
            "€", "£", "net worth", "wealth*", "bonus*",
            "argent", "banque*", "impôt*", "prêt*", "hypothèque*", "dinheiro", "banco*",
        ),
        (),
    ),
    "location": (
        "where you live",
        ("location", "locations", "address", "home", "where i live", "whereabouts",
         "residence", "adresse", "domicile", "endereço"),
        (
            "lives", "living", "lived", "reside", "resides", "residing", "resident", "residence",
            "home", "homes", "house", "houses", "apartment*", "flat", "condo*", "address*",
            "street*", "avenue*", "road", "neighbo*", "suburb*", "downtown", "city", "town",
            "village", "district", "moved", "moving", "relocat*", "hometown", "postal code",
            "zip code", "located",
            "habite*", "demeure*", "quartier*", "maison*", "moro", "mora", "bairro*", "casa",
        ),
        (),
    ),
    "credentials": (
        "passwords and codes",
        ("credential", "credentials", "password", "passwords", "passcode", "passcodes",
         "login", "logins", "pin", "pins", "codes", "security codes", "mot de passe",
         "mots de passe", "senha", "senhas"),
        (
            "credential*", "password*", "passcode*", "passphrase*", "pin", "pins", "nip",
            "door code*", "gate code*", "garage code*", "alarm code*", "security code*",
            "access code*", "unlock code*", "lock code*", "entry code*", "keypad code*",
            "verification code*", "recovery code*", "backup code*", "two-factor code*",
            "login*", "log-in*", "username*", "user name*", "sign-in*", "recovery email*",
            "recovery address*", "recovery phone*", "account recovery", "two-factor", "2fa",
            "mfa", "otp", "authenticator*", "security question*", "combination*", "combo",
            "token*", "secret", "secrets", "unlock*", "wi-fi", "wifi", "vault*", "keychain*",
            "mot de passe", "senha*",
        ),
        (),
    ),
    "travel": (
        "travel",
        ("travel", "travels", "trip", "trips", "vacation", "vacations", "holiday", "holidays",
         "voyage", "voyages", "viagem", "viagens"),
        (
            "travel*", "trip*", "vacation*", "holiday*", "flight*", "fly", "flies", "flew",
            "flying", "airport*", "airline*", "plane", "planes", "hotel*", "motel*", "hostel*",
            "airbnb", "resort*", "booked", "booking*", "itinerar*", "passport*", "visa*",
            "cruise*", "train", "trains", "road trip*", "abroad", "overseas", "layover*", "tour",
            "tours", "touring", "tourist*", "sightsee*", "destination*", "luggage", "suitcase*",
            "boarding", "jet lag", "getaway*", "honeymoon*", "camping", "visit*",
            "voyage*", "vacances", "vol", "vols", "viagem", "viagens", "férias", "voo*",
        ),
        (),
    ),
    "education": (
        "education",
        ("education", "school", "schooling", "studies", "study", "academic", "university",
         "college", "études", "école", "educação", "escola", "estudos"),
        (
            "educat*", "school*", "universit*", "college*", "campus", "degree*", "bachelor*",
            "master's", "masters", "mba", "phd", "ph.d", "doctorate", "diploma", "diplomas",
            "graduat*", "alumn*", "student*", "studies", "study", "studying", "studied",
            "courses", "coursework", "a course", "classes", "classmate*", "exam", "exams",
            "examination*", "grade*", "gpa", "thesis", "dissertation*", "professor*",
            "teacher*", "tutor", "tutors", "tutoring", "tuition", "semester*", "major",
            "majored", "majoring", "enrol*", "certificat*", "bootcamp*", "scholarship*",
            "lecture*", "homework", "academ*", "kindergarten", "high school",
            "école*", "études", "université*", "diplôme*", "escola*", "faculdade*", "curso*",
        ),
        (),
    ),
    "preference": (
        "preferences",
        ("preference", "preferences", "likes", "dislikes", "tastes", "likes and dislikes",
         "favourites", "favorites", "préférences", "preferências", "gostos"),
        (
            "prefer*", "favorite*", "favourite*", "fav", "likes", "liked", "would like", "love",
            "loves", "loved", "enjoy*", "hate*", "dislike*", "can't stand", "cannot stand",
            "fan of", "taste*", "fond of", "keen on",
            "aime", "adore", "déteste", "préfère*", "gosta*", "adora*", "odeia*", "prefere*",
        ),
        ("preference",),
    ),
    "government_id": (
        "government ID",
        ("government id", "government ids", "government identification", "id", "ids",
         "identification", "identity documents", "id documents", "passport", "papers",
         "pièces d'identité", "documentos"),
        (
            "passport*", "licen?e*", "permit", "permits", "id", "ids", "identification",
            "identity", "national id", "id card*", "sin", "ssn", "social insurance",
            "social security", "health card*", "health insurance number", "medicare", "ramq",
            "citizenship", "citizen", "birth certificate*", "certificate*", "residen* card*",
            "permanent residen*", "green card*", "visa*", "immigration", "registration number*",
            "tax id", "tax number", "nas", "cpf", "passeport*", "permis", "passaporte*",
            "carteira*",
        ),
        (),
    ),
    "legal": (
        "legal matters",
        ("legal", "law", "legal matters", "legal issues", "juridique", "jurídico", "lawyers"),
        (
            "legal*", "lawyer*", "attorney*", "solicitor*", "barrister*", "notar*", "paralegal*",
            "court", "courts", "courtroom", "judge*", "trial*", "lawsuit*", "sue", "sued",
            "suing", "litigat*", "contract*", "agreement*", "nda*", "settlement*", "custody",
            "divorce*", "last will", "testament*", "estate", "probate", "power of attorney",
            "arrest*", "charged", "charges", "convict*", "parole", "probation", "fined",
            "speeding ticket*", "parking ticket*", "dispute*", "mediation", "arbitrat*",
            "tribunal*", "trademark*", "patent*", "copyright*", "lease", "subpoena*", "testif*",
            "affidavit*", "avocat*", "procès", "advogad*", "processo*",
        ),
        (),
    ),
}

# Words that carry no topic in a rule: "don't keep anything about my ex" is the word "ex".
_FILLER = frozenset(
    """a an the my me i i'm mine our ours user user's users the user's his her their your yours
    do don't dont not no never stop please kindly retain retaining keep keeping store storing
    save saving remember remembering capture capturing record recording log logging hold note
    track tracking anything something nothing everything any all about on of for to from in
    with regarding related relating concerning info information details detail data facts
    fact stuff things thing memories memory personal private anymore name names again ever automatically
    is are be it this that these those and or ne pas rien sur de du des le la les mes mon ma
    não nada sobre meu minha meus minhas""".split()
)


def _fold(text: str) -> str:
    # Curly apostrophes and the case of each letter must not decide whether a rule matches.
    return unicodedata.normalize("NFKC", text).replace("’", "'").lower()


def _word_pattern(words: Iterable[str]) -> re.Pattern[str]:
    parts = []
    for word in words:
        escaped = re.escape(_fold(word)).replace(r"\*", r"[\w'-]*").replace(r"\?", ".")
        # A trailing "s" is accepted on every plain word, so "kitten" in a rule matches
        # "kittens" in a fact; the money signs stand alone and need no word edge.
        if word in ("$", "€", "£"):
            parts.append(re.escape(word))
        else:
            parts.append(r"(?<![\w'-])" + escaped + r"(?:s|es)?(?![\w-])")
    return re.compile("|".join(parts), re.IGNORECASE)


_TOPIC_PATTERNS = {key: _word_pattern(words) for key, (_, _, words, _) in _TOPICS.items()}
_NAME_TO_TOPIC: dict[str, str] = {}
for _key, (_label, _names, _words, _categories) in _TOPICS.items():
    _NAME_TO_TOPIC[_key.replace("_", " ")] = _key
    for _name in _names:
        _NAME_TO_TOPIC[_fold(_name)] = _key


def topics() -> dict[str, str]:
    """The topics a rule can name, key -> label."""
    return {key: label for key, (label, _, _, _) in _TOPICS.items()}


def _content_words(statement: str) -> list[str]:
    words = re.findall(r"[\w][\w'-]*", _fold(statement))
    kept = []
    for word in words:
        bare = re.sub(r"'s?$", "", word)
        if bare in _FILLER or word in _FILLER or len(bare) < 2:
            continue
        kept.append(bare)
    return kept


def parse(statement: str) -> dict:
    """Turn what the person said into a rule.

    "pets", "my pet info" and "Do not retain the user's pet information." all become the
    pet topic. Anything that names no topic keeps its own words, so "nothing about my ex"
    is the word "ex" and "don't keep Project Falcon" is the two words together.
    """
    text = " ".join(str(statement).split())[:MAX_RULE_LENGTH]
    if not text:
        raise ValueError("A rule needs a topic, such as 'pets' or 'my health'.")
    folded = _fold(text).strip(" .!")
    if folded in _NAME_TO_TOPIC:
        return {"topic": _NAME_TO_TOPIC[folded], "words": [], "statement": text}
    words = _content_words(text)
    if not words:
        raise ValueError("A rule needs a topic, such as 'pets' or 'my health'.")
    phrase = " ".join(words)
    for size in (3, 2, 1):
        for start in range(len(words) - size + 1):
            candidate = " ".join(words[start:start + size])
            if candidate in _NAME_TO_TOPIC:
                return {"topic": _NAME_TO_TOPIC[candidate], "words": [], "statement": text}
            # "pet" in "my pet's info" and "pets" both name the pet topic.
            singular = candidate[:-1] if candidate.endswith("s") else candidate
            if singular in _NAME_TO_TOPIC:
                return {"topic": _NAME_TO_TOPIC[singular], "words": [], "statement": text}
    return {"topic": None, "words": [phrase], "statement": text}


def label(rule: dict) -> str:
    if rule.get("topic") in _TOPICS:
        return _TOPICS[rule["topic"]][0]
    return ", ".join(rule.get("words") or []) or "a rule"


def matches(rule: dict, content: str, category: str | None = None) -> bool:
    topic = rule.get("topic")
    if topic in _TOPICS:
        if category and category in _TOPICS[topic][3]:
            return True
        return bool(_TOPIC_PATTERNS[topic].search(_fold(content)))
    words = rule.get("words") or []
    return bool(words) and bool(_word_pattern(words).search(_fold(content)))


def first_match(rules: Iterable[dict], content: str, category: str | None = None) -> dict | None:
    for rule in rules:
        if matches(rule, content, category):
            return rule
    return None


def reason_for(rule: dict) -> str:
    # The label is the person's own topic, never the text that matched it.
    return (
        f"You asked me not to keep {label(rule)} automatically, so nothing was saved. "
        "Ask me to remember it if you want this one kept."
    )


def loads(value: str | None) -> list[dict]:
    """Rules as stored in settings. A damaged value reads as no rules, not as an error that
    would stop every capture."""
    if not value:
        return []
    try:
        data = json.loads(value)
    except (TypeError, ValueError):
        return []
    rules = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        topic = item.get("topic") if item.get("topic") in _TOPICS else None
        words = [str(w) for w in item.get("words") or [] if str(w).strip()]
        if topic is None and not words:
            continue
        rules.append({
            "id": str(item.get("id") or ""),
            "topic": topic,
            "words": words,
            "statement": str(item.get("statement") or "")[:MAX_RULE_LENGTH],
            "created_at": str(item.get("created_at") or ""),
        })
    return rules


def dumps(rules: list[dict]) -> str:
    return json.dumps(rules, ensure_ascii=False, separators=(",", ":"))


def same(a: dict, b: dict) -> bool:
    return (a.get("topic"), sorted(a.get("words") or [])) == (b.get("topic"), sorted(b.get("words") or []))
