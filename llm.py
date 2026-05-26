from openai import OpenAI
from config import OPENROUTER_API_KEY, OPENROUTER_BASE_URL, LLM_MODEL
from datetime import datetime, timedelta
import json

client = OpenAI(
    api_key=OPENROUTER_API_KEY,
    base_url=OPENROUTER_BASE_URL
)

SYSTEM_PROMPT = """You are an expense parser. Today is {today}.

Return ONLY a JSON object. No explanation, no markdown, no extra text.

{{
  "intent": "log" | "query" | "edit" | "delete",
  "target_date": "YYYY-MM-DD",
  "breakfast": number or null,
  "lunch": number or null,
  "dinner": number or null,
  "other": number or null,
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

Date rules:
- today = {today}
- yesterday = {yesterday}
- tomorrow = {tomorrow}
- no date mentioned = {today}

Amount rules:
- Numbers only, no currency symbol
- "23块" or "RM23" = 23
- Non-meal expenses (grab, gym, shopee, netflix, etc) go into "other"

Remarks rules:
- For non-meal expenses, put description in remarks like: GYM(108), Grab(12)
- If multiple others: GYM(108), Grab(12), Gift(50)
- If user adds a note, append it to remarks
- Keep remarks concise

Delete rules:
- "delete my lunch" → edit_field="lunch", delete_scope="field"
- "clear today" or "delete all" → delete_scope="row", edit_field=null

Examples:

Input: "lunch nasi lemak 8, dinner mamak 15"
Output: {{"intent":"log","target_date":"{today}","breakfast":null,"lunch":8,"dinner":15,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null}}

Input: "grab to work 12, gym membership 108"
Output: {{"intent":"log","target_date":"{today}","breakfast":null,"lunch":null,"dinner":null,"other":120,"remarks":"Grab(12), GYM(108)","edit_field":null,"edit_value":null,"delete_scope":null}}

Input: "lunch 8, grab 12, shopee 50"
Output: {{"intent":"log","target_date":"{today}","breakfast":null,"lunch":8,"dinner":null,"other":62,"remarks":"Grab(12), Shopee(50)","edit_field":null,"edit_value":null,"delete_scope":null}}

Input: "昨天忘记记了，午餐麦当劳23块"
Output: {{"intent":"log","target_date":"{yesterday}","breakfast":null,"lunch":23,"dinner":null,"other":null,"remarks":"昨天忘记记了","edit_field":null,"edit_value":null,"delete_scope":null}}

Input: "how much today?"
Output: {{"intent":"query","target_date":"{today}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null}}

Input: "delete my lunch today"
Output: {{"intent":"delete","target_date":"{today}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":"lunch","edit_value":null,"delete_scope":"field"}}

Input: "clear today expenses"
Output: {{"intent":"delete","target_date":"{today}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":"row"}}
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
            max_tokens=300,
            temperature=0
        )

        raw = response.choices[0].message.content.strip()
        print(f"LLM: {raw}")

        # Strip markdown fences
        if "```" in raw:
            parts = raw.split("```")
            for part in parts:
                part = part.strip()
                if part.startswith("json"):
                    part = part[4:].strip()
                if part.startswith("{"):
                    raw = part
                    break

        # Extract JSON object
        start = raw.find("{")
        end = raw.rfind("}") + 1
        if start != -1 and end > start:
            raw = raw[start:end]

        parsed = json.loads(raw)

        # Normalize date to YYYY-MM-DD zero-padded
        if parsed.get("target_date"):
            try:
                parsed["target_date"] = datetime.strptime(
                    parsed["target_date"], "%Y-%m-%d"
                ).strftime("%Y-%m-%d")
            except ValueError:
                parsed["target_date"] = datetime.now().strftime("%Y-%m-%d")

        return parsed

    except Exception as e:
        print(f"LLM error: {e}")
        return None