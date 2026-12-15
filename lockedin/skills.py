"""A broad skills vocabulary used for keyword matching when Claude isn't available.

Hard skills weigh more than soft skills. You can always add your own keywords
to a resume in the UI; those count as hard skills.
"""

HARD_SKILLS = """
python; java; javascript; typescript; c++; c#; go; golang; rust; ruby; php; swift; kotlin; scala; r; matlab; sql;
nosql; bash; shell scripting; html; css; sass; react; react native; next.js; vue; angular; svelte; node.js; express;
django; flask; fastapi; spring boot; .net; asp.net; rails; ruby on rails; laravel; graphql; rest; rest api;
grpc; microservices; postgresql; postgres; mysql; sqlite; mongodb; redis; elasticsearch; dynamodb; cassandra;
snowflake; bigquery; redshift; databricks; spark; pyspark; hadoop; kafka; airflow; dbt; etl; data pipelines;
data warehousing; data modeling; pandas; numpy; scikit-learn; tensorflow; pytorch; keras; machine learning;
deep learning; nlp; natural language processing; computer vision; llm; large language models; generative ai;
prompt engineering; rag; statistics; statistical analysis; a/b testing; experimentation; data analysis;
data analytics; data visualization; tableau; power bi; looker; excel; advanced excel; vba; google sheets;
aws; amazon web services; azure; gcp; google cloud; docker; kubernetes; terraform; ansible; jenkins; ci/cd;
github actions; gitlab; git; linux; unix; devops; sre; site reliability; observability; datadog; prometheus;
grafana; networking; tcp/ip; cybersecurity; security; penetration testing; siem; soc; iam; identity and access management;
incident response; vulnerability management; compliance; soc 2; hipaa; gdpr; pci; iso 27001; nist;
ios; android; mobile development; web development; frontend; front-end; backend; back-end; full stack; full-stack;
api design; system design; distributed systems; cloud architecture; serverless; testing; unit testing; qa;
quality assurance; test automation; selenium; cypress; playwright; jest; pytest; agile; scrum; kanban; jira;
confluence; product management; product roadmap; roadmapping; user research; ux; ui; ux design; ui design;
user experience; figma; sketch; adobe xd; adobe creative suite; photoshop; illustrator; indesign; after effects;
premiere pro; video editing; graphic design; wireframing; prototyping; design systems; accessibility; wcag;
seo; sem; google analytics; google ads; facebook ads; paid social; social media; social media marketing;
content marketing; content strategy; copywriting; email marketing; marketing automation; hubspot; marketo;
salesforce; crm; lead generation; demand generation; growth marketing; brand strategy; public relations;
market research; competitive analysis; b2b; b2c; saas; sales; business development; account management;
customer success; customer service; customer support; zendesk; cold calling; negotiation; pipeline management;
quota attainment; financial analysis; financial modeling; forecasting; budgeting; fp&a; accounting; gaap;
accounts payable; accounts receivable; bookkeeping; quickbooks; netsuite; sap; erp; audit; tax; payroll;
investment banking; valuation; risk management; underwriting; operations; operations management;
supply chain; logistics; procurement; inventory management; lean; six sigma; project management; pmp;
program management; stakeholder management; change management; process improvement; vendor management;
human resources; recruiting; talent acquisition; onboarding; benefits administration; hris; workday;
employee relations; training and development; curriculum development; instructional design; teaching;
lesson planning; classroom management; tutoring; special education; iep; differentiated instruction;
k-12; higher education; student success; academic advising; edtech; canvas; google classroom; mentoring;
healthcare; patient care; clinical research; ehr; epic; medical billing; medical coding; nursing; cpr;
public health; pharmacy; laboratory; research; grant writing; technical writing; documentation; editing;
journalism; communications; event planning; fundraising; nonprofit; community outreach; volunteer management;
legal research; contract management; paralegal; real estate; construction; autocad; revit; solidworks;
cad; mechanical engineering; electrical engineering; civil engineering; manufacturing; robotics; embedded systems;
firmware; plc; hardware; arduino; raspberry pi; game development; unity; unreal engine; blockchain; solidity;
spanish; french; mandarin; bilingual; data entry; administrative support; scheduling; microsoft office;
microsoft word; powerpoint; outlook; google workspace; notion; airtable; zapier; no-code; shopify; wordpress;
cms; e-commerce; ecommerce; retail; hospitality; food service; cash handling; point of sale; pos
"""

SOFT_SKILLS = """
leadership; communication; teamwork; collaboration; problem solving; problem-solving; critical thinking;
time management; organization; attention to detail; adaptability; creativity; public speaking; presentation;
presentations; interpersonal; customer focus; self-starter; analytical; cross-functional; mentorship
"""


def _split(block: str) -> list[str]:
    return sorted({t.strip() for t in block.replace("\n", " ").split(";") if t.strip()})


HARD = _split(HARD_SKILLS)
SOFT = _split(SOFT_SKILLS)
ALL = HARD + SOFT
SOFT_SET = set(SOFT)

# Short or ambiguous terms that should only count with exact casing in the
# original text (e.g. "R" the language vs. the letter r, "Go" vs. "go").
CASE_SENSITIVE = {"r": "R", "go": "Go", "rest": "REST", "soc": "SOC", "qa": "QA", "ui": "UI", "ux": "UX",
                  "pos": "POS", "iep": "IEP", "sem": "SEM", "seo": "SEO", "plc": "PLC", "cad": "CAD",
                  "iam": "IAM", "lean": "Lean", "epic": "Epic", "canvas": "Canvas", "notion": "Notion",
                  "excel": "Excel", "unity": "Unity", "swift": "Swift", "rag": "RAG",
                  "llm": "LLM", "sre": "SRE", "cms": "CMS", "crm": "CRM", "erp": "ERP", "sap": "SAP"}


# Terms that mean the same thing for matching purposes.
SYNONYM_GROUPS = [
    {"data analysis", "data analytics", "statistical analysis", "analytics"},
    {"backend", "back-end"}, {"frontend", "front-end"}, {"full stack", "full-stack"},
    {"postgresql", "postgres"}, {"golang", "go"}, {"aws", "amazon web services"}, {"gcp", "google cloud"},
    {"machine learning", "ml"}, {"nlp", "natural language processing"}, {"llm", "large language models"},
    {"ui", "ui design"}, {"ux", "ux design", "user experience"}, {"qa", "quality assurance"},
    {"ecommerce", "e-commerce"}, {"customer support", "customer service"}, {"rest", "rest api"},
    {"problem solving", "problem-solving"}, {"presentation", "presentations"}, {"a/b testing", "experimentation"},
    {"ci/cd", "github actions", "jenkins"}, {"identity and access management", "iam"},
]
SYNONYMS = {t: g for g in SYNONYM_GROUPS for t in g}
