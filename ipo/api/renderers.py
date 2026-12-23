from rest_framework.renderers import JSONRenderer


class EnvelopeJSONRenderer(JSONRenderer):
    """Wraps every successful response as {"success": true, "data": ..., "meta": ...}.

    Paginated responses and errors are already enveloped and are passed through unchanged.
    """

    def render(self, data, accepted_media_type=None, renderer_context=None):
        response = (renderer_context or {}).get("response")
        if response is not None and response.status_code == 204:
            return b""
        if not (isinstance(data, dict) and "success" in data):
            data = {"success": True, "data": data, "meta": {}}
        return super().render(data, accepted_media_type, renderer_context)
