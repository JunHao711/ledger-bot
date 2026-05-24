from openai import OpenAI
from config import OPENROUTER_API_KEY, OPENROUTER_BASE_URL, LLM_MODEL
from datetime import datetime, timedelta
import json

client = OpenAI(
    api_key=OPENROUTER_API_KEY,
    base_url=OPENROUTER_BASE_URL
)

SYSTEM_PROMPT = """You are an expense parser. Today is {today}.

Return ONLY a JSON object with these fields. No explanation, no markdown.

{{
  "intent": "log" | "query" | "edit" | "delete",
  "target_date": "YYYY-MM-DD",
  "breakfast": number or null,
  "lunch": number or null,
  "dinner": number or null,
  "others": [{{"amount": number, "description": "string", "category": "string"}}] or [],
  "remarks": "string" or null,
  "edit_field": "breakfast"|"lunch"|"dinner"|"other"|"remarks" or null,
  "edit_value": number or null,
  "delete_scope": "field"|"row" or null
}}

Intent rules:
- "log" = recording expense
- "query" = asking about spending
- "edit" = changing existing entry
- "delete" = removing entry

Delete rules:
- "delete my lunch" → edit_field="lunch", delete_scope="field"
- "delete breakfast" → edit_field="breakfast", delete_scope="field"
- "clear today" or "delete all" → delete_scope="row", edit_field=null
- Always set edit_field to the meal being deleted

Date rules:
- today = {today}
- yesterday = {yesterday}
- tomorrow = {tomorrow}
- no date mentioned = {today}

Amount rules:
- Extract numbers only, no currency symbol
- "23块" or "RM23" = 23
- Grab/transport/Netflix/shopping go into "others" list

Input: "delete my lunch today"
Example output:
{{"intent":"delete","target_date":"{today}","breakfast":null,"lunch":null,"dinner":null,"others":[],"remarks":null,"edit_field":"lunch","edit_value":null,"delete_scope":"field"}}

Input: "clear today expenses"
Example output:
{{"intent":"delete","target_date":"{today}","breakfast":null,"lunch":null,"dinner":null,"others":[],"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":"row"}}
"""

def get_prompt() -> str:
    today = datetime.now().strftime("%Y-%m-%d")
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    return SYSTEM_PROMPT.format(today=today, yesterday=yesterday, tomorrow=tomorrow)

def parse_expense(user_message: str) -> dict | None:
    try:
        response = client.chat.completions.create(
            model=LLM_MODEL,
            messages=[
                {"role": "system", "content": get_prompt()},
                {"role": "user", "content": user_message}
            ],
            max_tokens=500,
            temperature=0
        )

        raw = response.choices[0].message.content.strip()

        # Strip markdown fences if model returns them
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        raw = raw.strip()

        return json.loads(raw)

    except Exception as e:
        print(f"LLM error: {e}")
        return None