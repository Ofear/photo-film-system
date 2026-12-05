"""Dependency wiring.

One object holds every port, so a test constructs the whole API with an explicit clock, seeded
tokens and in-memory repositories, and production swaps implementations without touching a route.
The container is attached to `app.state`, not read from a module global — two apps in one process
must not share a ledger.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime

from .billing.repository import (
    InMemoryLedgerRepo,
    InMemoryReservationRepo,
    InMemorySubscriptionRepo,
    LedgerRepo,
    ReservationRepo,
    SubscriptionRepo,
)
from .billing.service import CreditService
from .clock import Clock, FixedClock, SystemClock
from .db import DATABASE_URL_ENV, Database, database_url
from .entitlements import EntitlementGate, Quoter
from .identity import Role, Tenant, TokenStore, User
from .ids import IdFactory
from .memory import (
    InMemoryAssetRepo,
    InMemoryConsentRepo,
    InMemoryCurationRepo,
    InMemoryEscalationRepo,
    InMemoryEscalationResolutionRepo,
    InMemoryGateRepo,
    InMemoryJobRepo,
    InMemoryProjectRepo,
    InMemoryRenditionRepo,
    InMemoryStoryboardRepo,
    InMemoryTenantRepo,
    InMemoryUserRepo,
    LocalReplanner,
    RecordingIngestSink,
    RecordingJobLauncher,
)
from .repositories import (
    AssetRepo,
    ConsentRepo,
    CurationRepo,
    EscalationRepo,
    EscalationResolutionRepo,
    GateRepo,
    IngestSink,
    JobLauncher,
    JobRepo,
    ProjectRepo,
    RenditionRepo,
    Replanner,
    StoryboardRepo,
    TenantRepo,
    UserRepo,
)
from .signing import DEFAULT_TTL_S, HmacUrlSigner, UrlSigner


@dataclass
class Container:
    clock: Clock = field(default_factory=FixedClock)
    ids: IdFactory = field(default_factory=IdFactory)
    tokens: TokenStore = field(default_factory=TokenStore)

    tenants: TenantRepo = field(default_factory=InMemoryTenantRepo)
    users: UserRepo = field(default_factory=InMemoryUserRepo)
    projects: ProjectRepo = field(default_factory=InMemoryProjectRepo)
    consents: ConsentRepo = field(default_factory=InMemoryConsentRepo)
    assets: AssetRepo = field(default_factory=InMemoryAssetRepo)
    curation: CurationRepo = field(default_factory=InMemoryCurationRepo)
    storyboards: StoryboardRepo = field(default_factory=InMemoryStoryboardRepo)
    gates: GateRepo = field(default_factory=InMemoryGateRepo)
    jobs: JobRepo = field(default_factory=InMemoryJobRepo)
    escalations: EscalationRepo = field(default_factory=InMemoryEscalationRepo)
    escalation_resolutions: EscalationResolutionRepo = field(
        default_factory=InMemoryEscalationResolutionRepo
    )
    renditions: RenditionRepo = field(default_factory=InMemoryRenditionRepo)

    ledger: LedgerRepo = field(default_factory=InMemoryLedgerRepo)
    reservations: ReservationRepo = field(default_factory=InMemoryReservationRepo)
    subscriptions: SubscriptionRepo = field(default_factory=InMemorySubscriptionRepo)

    ingest: IngestSink = field(default_factory=RecordingIngestSink)
    launcher: JobLauncher = field(default_factory=RecordingJobLauncher)
    #: S4's front door for a Gate B edit. The API never plans (`docs/08 §3`), so a re-plan is a
    #: port call — swapped for `pfs_planning.FilmPlanner` in Wave 3.
    replanner: Replanner = field(default_factory=LocalReplanner)

    #: The database, when there is one. `None` is the in-memory build, which is the default and
    #: which the whole fast suite runs against. Held so a test or a shutdown hook can close the
    #: connections; nothing else reads it.
    db: Database | None = None

    #: Exact origins allowed to call this API from a browser. **Empty means no CORS middleware at
    #: all**, which is the default and which leaves every response byte-for-byte as it was: the
    #: recommended deployment serves the app and the API from one origin, where the question does
    #: not arise (`docs/ccr/web-real-api-needs-cors-and-a-token.md` §1, option (a)). Populate it
    #: with `cors.origins_from_env()` for a deployment that needs option (b). Never `"*"` —
    #: `cors.parse_origins` refuses it, with the reasoning in that module's docstring.
    cors_allow_origins: tuple[str, ...] = ()

    signing_secret: bytes = b"dev-only-not-a-production-secret"
    media_base_url: str = "https://media.pfs.local/v1"
    url_ttl_s: int = DEFAULT_TTL_S

    credits: CreditService = field(init=False)
    quoter: Quoter = field(init=False)
    entitlements: EntitlementGate = field(init=False)
    signer: UrlSigner = field(init=False)

    def __post_init__(self) -> None:
        self.credits = CreditService(
            ledger=self.ledger,
            reservations=self.reservations,
            subscriptions=self.subscriptions,
            clock=self.clock,
            ids=self.ids,
        )
        self.quoter = Quoter()
        self.entitlements = EntitlementGate(self.credits)
        self.signer = HmacUrlSigner(
            secret=self.signing_secret, base_url=self.media_base_url, clock=self.clock
        )

    # -- convenience used by tests and by first-run provisioning ----------- #

    def provision(
        self, *, tenant_name: str, email: str, token: str, role: Role = Role.OWNER
    ) -> tuple[Tenant, User]:
        """Create a tenant, its first user and a bearer token."""
        now: datetime = self.clock.now()
        tenant = self.tenants.put(
            Tenant(id=self.ids.next("ten"), name=tenant_name, created_at=now)
        )
        user = self.users.put(
            User(id=self.ids.next("usr"), tenant_id=tenant.id, email=email, role=role)
        )
        self.tokens.issue(token, user)
        return tenant, user


def postgres_container(
    dsn: str | None = None,
    *,
    clock: Clock | None = None,
    apply_migrations: bool = True,
    **overrides: object,
) -> Container:
    """A container whose fifteen repositories and its token store are Postgres tables.

    Everything else is unchanged: the same routes, the same `CreditService`, the same projections.
    The swap is the point — `docs/08` calls for fakes to be replaced one section at a time without
    a route being touched, and this is that call site.

    Three ports stay in memory whatever the DSN, because they are not persistence:
    `RecordingIngestSink`, `RecordingJobLauncher` and `LocalReplanner` stand in for S2, S6 and S4.
    A Postgres-backed `Replanner` would be S4's planner in this section's directory.

    `apply_migrations=False` is for a process that must not touch the schema — a second worker, or
    a deployment where migrations are a separate step.
    """
    resolved = dsn or database_url()
    if resolved is None:
        raise RuntimeError(
            f"no database configured: pass a dsn or set ${DATABASE_URL_ENV}. The in-memory "
            f"Container() is the default and needs neither."
        )
    # Constructed first, so a machine without the driver gets the named error from
    # `Database.__init__` rather than a bare ModuleNotFoundError from the imports below.
    db = Database(resolved)

    # Imported here, not at module scope: these three modules import psycopg, which is the
    # optional `postgres` extra. A top-level import would make `import pfs_api` — and therefore
    # every test in this section — fail on a machine without the driver.
    from .billing.postgres import (
        PostgresLedgerRepo,
        PostgresReservationRepo,
        PostgresSubscriptionRepo,
    )
    from .postgres import (
        PostgresAssetRepo,
        PostgresConsentRepo,
        PostgresCurationRepo,
        PostgresEscalationRepo,
        PostgresEscalationResolutionRepo,
        PostgresGateRepo,
        PostgresJobRepo,
        PostgresProjectRepo,
        PostgresRenditionRepo,
        PostgresStoryboardRepo,
        PostgresTenantRepo,
        PostgresTokenStore,
        PostgresUserRepo,
    )

    if apply_migrations:
        db.apply_migrations()

    ids = IdFactory()
    # Sequential ids are per-process, and the rows they name now outlive the process. Without this
    # a restart mints `prj_000001` again and `put` overwrites the project that already holds it.
    ids.resume_after(db.id_counters())

    return Container(
        db=db,
        ids=ids,
        clock=clock if clock is not None else SystemClock(),
        tokens=PostgresTokenStore(db),
        tenants=PostgresTenantRepo(db),
        users=PostgresUserRepo(db),
        projects=PostgresProjectRepo(db),
        consents=PostgresConsentRepo(db),
        assets=PostgresAssetRepo(db),
        curation=PostgresCurationRepo(db),
        storyboards=PostgresStoryboardRepo(db),
        gates=PostgresGateRepo(db),
        jobs=PostgresJobRepo(db),
        escalations=PostgresEscalationRepo(db),
        escalation_resolutions=PostgresEscalationResolutionRepo(db),
        renditions=PostgresRenditionRepo(db),
        ledger=PostgresLedgerRepo(db),
        reservations=PostgresReservationRepo(db),
        subscriptions=PostgresSubscriptionRepo(db),
        **overrides,  # type: ignore[arg-type]
    )


def engine_container(
    base: Container,
    *,
    runtimes: object,
    plan_requests: object,
    compiler: object = None,
) -> Container:
    """`base`, with the two fakes that stand in for the engine replaced by the real thing.

    The two ports this swaps are the only reason a user could press every button in the web app and
    still not cause a film to exist:

    * `launcher` — `RecordingJobLauncher` *"records launches instead of running them"*, so
      `POST /jobs` reserved credits, wrote a row and generated nothing.
    * `replanner` — `LocalReplanner` applied a Gate B edit **without a planner**, so it could not
      re-run `validate_static` and could not re-write the prose for a transition the user changed.

    Both real implementations live in `pfs_pipeline`, which is the only package allowed to know both
    this section's names and the engine's (`docs/08 §2`). They are imported inside the function so
    `import pfs_api` keeps costing nothing — the same reason `postgres_container` defers its driver.

    **This is a separate builder rather than a new default, and that is deliberate.** Two things
    have to be supplied that this section cannot invent, and defaulting either would produce the
    exact failure `pfs_pipeline` exists to remove — something that looks wired and is not:

    * `runtimes` must answer `runtime_for(LaunchRequest) -> Runtime`, and a `Runtime` needs a
      `VideoModel` and a `CreditLedger`. **The ledger is an open money question**, not an omission:
      `POST /jobs` already reserved the tenant's credits and hands over a `reservation_id` that
      nothing in the orchestrator reads, so a launcher given a fresh ledger would run a real film
      against imaginary credits while the real reservation expired unconsumed. Read
      `docs/ccr/two-credit-ledgers-price-the-same-film-differently.md` before choosing one.
    * `plan_requests` must answer `request_for(tenant_id, project_id) -> PlanRequest`. The API does
      not hold `PhotoFacts` and should not; whoever ran stages ①-⑦ does.

    `compiler` is S5's, and it is optional for one honest reason: without it a join whose transition
    the user changed comes back with its prose fields empty, rather than carrying a beat line that
    describes a coat which is no longer in the shot.
    """
    from pfs_pipeline import OrchestratorJobLauncher, PipelineReplanner

    return replace(
        base,
        launcher=OrchestratorJobLauncher(runtimes=runtimes),  # type: ignore[arg-type]
        replanner=PipelineReplanner(  # type: ignore[arg-type]
            requests=plan_requests,  # type: ignore[arg-type]
            compiler=compiler,
        ),
    )
