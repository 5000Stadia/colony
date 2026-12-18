"""Publisher documentation for display only. No callable tools or sign-in settings.

A directory record may cite a guide only at the exact listing and address
checked against it. Never derive guide links or capabilities from a listing.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Guide:
    publisher: str
    endpoint: str
    source: str
    setup: str
    reads: str
    approvals: str
    listing: str = ""


GOOGLE = "https://developers.google.com/workspace/guides/configure-mcp-servers"

GUIDES = {
    "Linear": Guide("Linear", "https://mcp.linear.app/mcp", "https://linear.app/docs/mcp",
                    "Sign in with Linear", "One issue", "Each issue edit", "app.linear/linear"),
    "Google Calendar": Guide("Google", "https://calendarmcp.googleapis.com/mcp/v1",
                             "https://developers.google.com/workspace/calendar/api/guides/configure-mcp-server",
                             "Set up a Google Cloud client and sign in with Google",
                             "Events on one calendar", "Each new event"),
    "Gmail": Guide("Google", "https://gmailmcp.googleapis.com/mcp/v1", GOOGLE,
                   "Google Cloud client and Google sign-in", "Search and read messages", "Each message sent"),
    "Google Drive": Guide("Google", "https://drivemcp.googleapis.com/mcp/v1", GOOGLE,
                          "Google Cloud client and Google sign-in", "Find files", "Each file change"),
    "GitHub": Guide("GitHub", "https://api.githubcopilot.com/mcp/",
                    "https://github.com/github/github-mcp-server#remote-github-mcp-server",
                    "GitHub App or OAuth App for sign-in", "Repository issues", "Each issue edit"),
    "Notion": Guide("Notion", "https://mcp.notion.com/mcp",
                    "https://developers.notion.com/guides/mcp/get-started-with-mcp",
                    "Notion workspace authorization", "Search pages", "Each page change", "com.notion/mcp"),
    "Slack": Guide("Slack", "https://mcp.slack.com/mcp", "https://docs.slack.dev/ai/slack-mcp-server/",
                   "Registered Slack app and workspace approval", "Search channels", "Each message sent"),
    "Atlassian": Guide("Atlassian", "https://mcp.atlassian.com/v2/mcp",
                       "https://github.com/atlassian/atlassian-mcp-server", "Eligible Atlassian Cloud account",
                       "Jira issues and Confluence pages", "Each issue or page edit", "com.atlassian/atlassian-mcp-server"),
    "Stripe": Guide("Stripe", "https://mcp.stripe.com", "https://docs.stripe.com/mcp", "Stripe sign-in",
                    "List customers", "Each payment or refund", "com.stripe/mcp"),
    "WordPress.com": Guide("WordPress.com", "https://public-api.wordpress.com/wpcom/v2/mcp/v1",
                           "https://wordpress.com/support/mcp/connect-custom-mcp-client/",
                           "WordPress.com account with site tools enabled", "Depends on enabled site tools",
                           "Each site change or publication"),
    "Webflow": Guide("Webflow", "https://mcp.webflow.com/mcp",
                     "https://developers.webflow.com/mcp/reference/how-it-works",
                     "Webflow sign-in and site authorization", "Site information",
                     "Each site change or publication", "com.webflow/mcp"),
    "Netlify": Guide("Netlify", "https://mcp.netlify.com/mcp",
                     "https://docs.netlify.com/build/build-with-ai/agent-setup-guides/agent-setup-overview/",
                     "Netlify sign-in", "Site information", "Each deployment"),
    "Vercel": Guide("Vercel", "https://mcp.vercel.com", "https://vercel.com/docs/agent-resources/vercel-mcp",
                    "Vercel sign-in", "Deployment information", "Each deployment", "com.vercel/vercel-mcp"),
    "Cloudflare": Guide("Cloudflare", "https://mcp.cloudflare.com/mcp",
                        "https://developers.cloudflare.com/agents/model-context-protocol/cloudflare/servers-for-cloudflare/",
                        "Cloudflare sign-in with limited permissions", "Account configuration",
                        "Each API call until its scope has been reviewed"),
    "Supabase": Guide("Supabase", "https://mcp.supabase.com/mcp", "https://supabase.com/docs/guides/ai-tools/mcp",
                      "Sign in with Supabase and select a development project", "List tables in read-only mode",
                      "Each database change", "com.supabase/mcp"),
}

BY_LISTING = {g.listing: title for title, g in GUIDES.items() if g.listing}
