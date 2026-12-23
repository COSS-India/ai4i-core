"""
title: AI4I Language Tools
description: Translate, transliterate and detect the language of text through the AI4I inference API
version: 1.0.0

Calls the AI4I platform's inference API (the same orchestrated APIs the
platform's own UI uses) with an AI4I API key. The key never appears in this
file: register the server with it and harness adds it to every request sent
to endpoint_url's host.

Register it (POST /api/v1/tool-servers):

    {
      "name": "in.<your-institution>.ai4i-language",
      "source_type": "custom_python",
      "python_code": "<this file>",
      "endpoint_url": "https://dev.ai4inclusion.org",
      "auth_header": "Authorization",
      "auth_scheme": "Bearer",
      "api_key": "<your AI4I API key>"
    }

Requests go out as `Authorization: Bearer <your key>`, which is what the AI4I
gateway expects. Without a valid key the gateway answers 401.

Language codes are ISO 639 codes such as en, hi, ta, ml, bn, kn, te, mr.
The platform picks a model for the language pair; to pin one, set the
matching *_SERVICE_ID below to a serviceId from the model catalogue.
"""

API = "https://dev.ai4inclusion.org/api/v1"

NMT_SERVICE_ID = ""
TRANSLITERATION_SERVICE_ID = ""
LANGUAGE_DETECTION_SERVICE_ID = ""


def _with_service(body, service_id):
    if service_id:
        body["serviceId"] = service_id
    return body


def _problem(response):
    status = response["status"]
    if status == 401:
        return "The AI4I API key was rejected (401). Ask an admin to check the key stored for this tool."
    if status == 403:
        return "The AI4I API key may not use this service (403)."
    if status == 429:
        return "The AI4I quota for this key is used up (429). Try again later."
    detail = response["text"][:300]
    return f"The AI4I API answered {status}: {detail}"


def _first_output(response):
    data = response["json"] or {}
    outputs = data.get("output") or []
    if not outputs:
        raise ValueError("The AI4I API returned no output")
    return outputs[0]


class Tools:
    async def translate(self, text: str, source_language: str, target_language: str) -> str:
        """
        Translate text from one Indian or English language to another.
        :param text: The text to translate.
        :param source_language: Language code of the text, for example en.
        :param target_language: Language code to translate into, for example hi.
        """
        body = {
            "input": [{"source": text}],
            "config": {
                "language": {
                    "sourceLanguage": source_language,
                    "targetLanguage": target_language,
                }
            },
        }
        response = await http_request(
            "POST",
            f"{API}/nmt/inference",
            json=_with_service(body, NMT_SERVICE_ID),
        )
        if response["status"] != 200:
            return _problem(response)
        return _first_output(response).get("target", "")

    async def transliterate(self, text: str, source_language: str, target_language: str) -> str:
        """
        Write text in another script without translating it, for example namaste into नमस्ते.
        :param text: The text to transliterate.
        :param source_language: Language code of the text's current script, for example en.
        :param target_language: Language code of the script to write it in, for example hi.
        """
        body = {
            "input": [{"source": text}],
            "config": {
                "language": {
                    "sourceLanguage": source_language,
                    "targetLanguage": target_language,
                }
            },
        }
        response = await http_request(
            "POST",
            f"{API}/transliteration/inference",
            json=_with_service(body, TRANSLITERATION_SERVICE_ID),
        )
        if response["status"] != 200:
            return _problem(response)
        target = _first_output(response).get("target", "")
        if isinstance(target, list):
            return target[0] if target else ""
        return target

    async def detect_language(self, text: str) -> dict:
        """
        Find which language a piece of text is written in.
        :param text: The text to check.
        """
        body = {"input": [{"source": text}], "config": {}}
        response = await http_request(
            "POST",
            f"{API}/language-detection/inference",
            json=_with_service(body, LANGUAGE_DETECTION_SERVICE_ID),
        )
        if response["status"] != 200:
            return {"error": _problem(response)}
        predictions = _first_output(response).get("langPrediction") or []
        if not predictions:
            return {"error": "The AI4I API could not tell the language"}
        best = predictions[0]
        return {"language": best.get("langCode"), "score": best.get("langScore")}
