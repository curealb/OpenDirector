# Ark video availability regression evidence

Issue: https://github.com/ThinkFlowLab/OpenDirector/issues/675

This evidence covers generation capability discovery and parameter projection. It does not claim a successful real-provider video generation or new standalone video tools.

## Reproduction

Configure a video model with protocol `volcengine`, model ID `doubao-seedance-2-0-260128`, a synthetic base URL `https://gateway.example/doubao/api/v3`, and automatic capability checks disabled. No real credentials are used.

On base `461f31e44249fcccc12f152adc1e2b79b3348b50`, availability returns `unknown/adapter_not_mapped` and no operations. The five tests in `tests/test_ark_availability.py` all fail on that base.

With this fix, availability returns `unknown/not_checked`, with `text_to_video` and `image_to_video` requests at `/doubao/api/v3/contents/generations/tasks`. [The sanitized receipt](availability-receipt.json) records both results for the same input.

## Visible result

Start the API with an isolated temporary data directory, configure the synthetic model above, and open Settings > Model access > Video > Service capabilities. [The screenshot](ark-availability-after.png) shows the actual OpenDirector capability card: both video operations are listed and the service remains unchecked. The existing frontend production build is used with the candidate backend; no frontend code changes are part of this fix.

![Ark video capability card](ark-availability-after.png)

## Validation

The following selection passed 196 tests on Windows with FFmpeg and ffprobe on PATH:

```sh
python -m pytest tests/test_ark_availability.py tests/test_model_availability.py tests/test_capability_contract_integration.py tests/test_video_resolution.py tests/test_creation_parameters.py -q --tb=short
```

The existing generation tests use HTTP model doubles and real local test media. No paid provider call was made for this validation. UI copy, generation transport, persistence and standalone video tool support are unchanged.

## Duration normalization follow-up

The follow-up extracts `normalize_ark_parameters` for both admission and the Ark POST payload. It changes no UI behavior. The screenshot above was captured on the original PR revision `29c7d53e017d2eacc60a4f668b85f5c89ded5b80`; it is historical UI evidence, not a new screenshot of the follow-up. Six new HTTP-double cases compare the actual JSON duration against admission for integer floats, integers, fractional values, booleans, strings and omitted duration, and verify input is not mutated. No real gateway task was created.
