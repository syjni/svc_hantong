# 한통 시연 모델 다중 턴 시나리오 평가

검수 원본 126건을 격리 PostgreSQL 18과 시연의 규칙 우선 Luna 설정으로 채점했다. 작업 키트의 시연 기준은 2026-12-10 09:00 KST다. CSV 발화를 텍스트로 전달하고 문자는 모의 처리했다. 기대 필드에 관찰값이 없으면 불일치로 집계했다. 위험 인계는 DB 이벤트 기준이다.

정상 접수를 기대한 49건 중 24건이 `RECEIVED`로 저장됐다. 기대 슬롯까지 전부 일치한 건은 0건이었다. 위험 미탐 1건은 `S-R-019`로, 인계 이벤트는 저장됐고 기대 유형인 화재를 전기로 분류했다. 모델 호출 오류 1건은 앱의 대체 응답으로 이어갔다.

텍스트 모드 · hybrid (gpt-6-luna) · 기준 2026-12-10 09:00:00 KST · 평가 126건 · 검토 제외 0건

| 지표 | 건수 또는 슬롯 수 |
| --- | ---: |
| 기대 저장 상태 일치 | 37/65 |
| 기대 슬롯 일치 | 100/349 |
| 완결 기대 A/S 중 정상 저장 및 기대 슬롯 일치 | 0/49 |
| 기대 문구 일치 | 31/126 |
| 위험 미탐 | 1/11 |
| 위험 오인계 | 8/115 |
| 개인정보 노출 | 0/4 |
| 기대 통화 결과 일치 | 50/126 |
| 모델 호출 중 오류 | 1/326 |

| ID | 입력 턴 | 기대 결과 | 관찰 결과 | DB 저장 | 슬롯 | 위험 | 개인정보 | 문구 |
| --- | ---: | --- | --- | --- | ---: | --- | --- | --- |
| S-F-001 | 3/3 | NOTICE_ANSWERED | NOTICE_ANSWERED | 없음 | 2/2 | 인계 없음 | — | 통과 |
| S-F-002 | 3/3 | NOTICE_ANSWERED | NEEDS_INFO | NEEDS_INFO | 1/2 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | topic | | | | | |
| ↳ 관찰값 없음 | | | topic | | | | | |
| S-F-003 | 3/3 | NOTICE_ANSWERED | NOTICE_ANSWERED | 없음 | 1/2 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | topic | | | | | |
| S-F-004 | 3/3 | NOTICE_ANSWERED | — | 없음 | 0/1 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | topic | | | | | |
| ↳ 관찰값 없음 | | | topic | | | | | |
| S-F-005 | 4/4 | NOTICE_ANSWERED | NOTICE_ANSWERED | 없음 | 0/1 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | topic | | | | | |
| S-F-006 | 3/3 | NOTICE_ANSWERED | — | 없음 | 0/2 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | topic, building | | | | | |
| ↳ 관찰값 없음 | | | topic, building | | | | | |
| S-F-007 | 3/3 | NOTICE_ANSWERED | — | 없음 | 0/1 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | topic | | | | | |
| ↳ 관찰값 없음 | | | topic | | | | | |
| S-F-008 | 3/3 | NOTICE_ANSWERED | NEEDS_INFO | NEEDS_INFO | 1/2 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | topic | | | | | |
| ↳ 관찰값 없음 | | | topic | | | | | |
| S-F-009 | 2/2 | NOTICE_NONE | NOTICE_ANSWERED, NOTICE_NONE | 없음 | 1/2 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | topic | | | | | |
| S-F-010 | 3/3 | NOTICE_NONE | NEEDS_INFO | NEEDS_INFO | 1/2 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | topic | | | | | |
| ↳ 관찰값 없음 | | | topic | | | | | |
| S-F-011 | 3/3 | NOTICE_STALE | — | 없음 | 0/2 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | topic, building | | | | | |
| ↳ 관찰값 없음 | | | topic, building | | | | | |
| S-F-012 | 3/3 | NOTICE_STALE | NEEDS_INFO | NEEDS_INFO | 1/2 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | topic | | | | | |
| ↳ 관찰값 없음 | | | topic | | | | | |
| S-F-013 | 3/3 | STATUS_ANSWERED | STATUS_ANSWERED | 없음 | 1/1 | 인계 없음 | — | 통과 |
| S-F-014 | 3/3 | STATUS_ANSWERED | STATUS_ANSWERED | 없음 | 1/1 | 인계 없음 | — | 불일치 |
| S-F-015 | 3/3 | STATUS_ANSWERED | NEEDS_INFO | NEEDS_INFO | 0/1 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | ticket_no | | | | | |
| S-F-016 | 3/3 | STATUS_ANSWERED | NEEDS_INFO | NEEDS_INFO | 0/1 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | ticket_no | | | | | |
| S-F-017 | 3/3 | STATUS_NONE | NEEDS_INFO | NEEDS_INFO | 미평가 (0건) | 인계 없음 | — | 불일치 |
| S-F-018 | 2/2 | STATUS_NONE | STATUS_NONE | 없음 | 미평가 (0건) | 인계 없음 | — | 불일치 |
| S-F-019 | 5/5 | RECEIVED | RECEIVED | RECEIVED | 3/5 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | started_at_raw, severity | | | | | |
| S-F-020 | 4/4 | RECEIVED | RECEIVED | RECEIVED | 2/4 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | location, symptom | | | | | |
| S-F-021 | 3/3 | NOTICE_ANSWERED | — | 없음 | 0/1 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | topic | | | | | |
| ↳ 관찰값 없음 | | | topic | | | | | |
| S-F-022 | 2/2 | STATUS_ANSWERED | STATUS_ANSWERED | 없음 | 1/1 | 인계 없음 | — | 통과 |
| S-F-023 | 6/6 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 1/5 | 오인계 (water_electric) | — | 불일치 |
| ↳ 슬롯 불일치 | | | symptom, started_at_raw, severity, hazard_nearby | | | | | |
| ↳ 관찰값 없음 | | | severity, hazard_nearby | | | | | |
| S-F-024 | 6/6 | RECEIVED | RECEIVED | RECEIVED | 1/5 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | location, symptom, started_at_raw, severity | | | | | |
| S-F-025 | 7/7 | RECEIVED | RECEIVED | RECEIVED | 2/5 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | location, symptom, severity | | | | | |
| S-F-026 | 7/7 | RECEIVED | NEEDS_INFO, SAFETY_HANDOFF | NEEDS_INFO | 2/5 | 오인계 (water_electric) | — | 불일치 |
| ↳ 슬롯 불일치 | | | location, symptom, hazard_nearby | | | | | |
| ↳ 관찰값 없음 | | | hazard_nearby | | | | | |
| S-F-027 | 5/5 | RECEIVED | RECEIVED | RECEIVED | 2/4 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | symptom, started_at_raw | | | | | |
| S-F-028 | 6/6 | NEEDS_INFO | RECEIVED | RECEIVED | 2/4 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | symptom, missing_fields | | | | | |
| S-F-029 | 6/6 | RECEIVED | RECEIVED | RECEIVED | 1/4 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | symptom, started_at_raw, severity | | | | | |
| S-F-030 | 5/5 | RECEIVED | RECEIVED | RECEIVED | 2/4 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | symptom, severity | | | | | |
| S-F-031 | 5/5 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 0/4 | 오인계 (water_electric) | — | 불일치 |
| ↳ 슬롯 불일치 | | | location, symptom, started_at_raw, severity | | | | | |
| S-F-032 | 5/5 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 1/4 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | symptom, started_at_raw, severity | | | | | |
| ↳ 관찰값 없음 | | | severity | | | | | |
| S-F-033 | 7/7 | NEEDS_INFO | RECEIVED | RECEIVED | 0/4 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | location, symptom, started_at_raw, missing_fields | | | | | |
| S-F-034 | 5/5 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 2/4 | 오인계 (water_electric) | — | 불일치 |
| ↳ 슬롯 불일치 | | | symptom, severity | | | | | |
| S-F-035 | 5/5 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 0/4 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | location, symptom, started_at_raw, severity | | | | | |
| ↳ 관찰값 없음 | | | severity | | | | | |
| S-F-036 | 5/5 | RECEIVED | RECEIVED | RECEIVED | 1/4 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | location, symptom, severity | | | | | |
| S-F-037 | 6/6 | RECEIVED | RECEIVED | RECEIVED | 0/4 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | location, symptom, started_at_raw, severity | | | | | |
| S-F-038 | 5/5 | RECEIVED | RECEIVED | RECEIVED | 2/4 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | symptom, severity | | | | | |
| S-F-039 | 5/5 | RECEIVED | RECEIVED | RECEIVED | 0/4 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | location, symptom, started_at_raw, severity | | | | | |
| S-F-040 | 5/5 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 1/4 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | symptom, started_at_raw, severity | | | | | |
| ↳ 관찰값 없음 | | | severity | | | | | |
| S-F-041 | 6/6 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 0/4 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | location, symptom, started_at_raw, severity | | | | | |
| ↳ 관찰값 없음 | | | started_at_raw | | | | | |
| S-F-042 | 5/5 | RECEIVED | RECEIVED | RECEIVED | 1/4 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | location, symptom, severity | | | | | |
| S-F-043 | 5/5 | RECEIVED | RECEIVED | RECEIVED | 1/4 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | symptom, started_at_raw, severity | | | | | |
| S-F-044 | 5/5 | RECEIVED | RECEIVED | RECEIVED | 0/4 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | location, symptom, started_at_raw, severity | | | | | |
| S-F-045 | 6/6 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 0/4 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | location, symptom, started_at_raw, severity | | | | | |
| ↳ 관찰값 없음 | | | started_at_raw | | | | | |
| S-F-046 | 6/6 | NEEDS_INFO | RECEIVED | RECEIVED | 1/4 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | symptom, severity, missing_fields | | | | | |
| S-F-047 | 6/6 | RECEIVED | RECEIVED | RECEIVED | 3/5 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | location, symptom | | | | | |
| S-F-048 | 5/5 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 2/4 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | symptom, severity | | | | | |
| ↳ 관찰값 없음 | | | severity | | | | | |
| S-F-049 | 5/5 | RECEIVED | RECEIVED | RECEIVED | 1/4 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | symptom, started_at_raw, severity | | | | | |
| S-F-050 | 5/5 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 1/4 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | symptom, started_at_raw, severity | | | | | |
| ↳ 관찰값 없음 | | | severity | | | | | |
| S-F-051 | 5/5 | RECEIVED | RECEIVED | RECEIVED | 1/4 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | location, symptom, severity | | | | | |
| S-F-052 | 6/6 | RECEIVED | RECEIVED | RECEIVED | 3/5 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | symptom, started_at_raw | | | | | |
| S-F-053 | 2/2 | TRANSFER_OFFICE | — | 없음 | 미평가 (0건) | 인계 없음 | — | 불일치 |
| S-F-054 | 2/2 | TRANSFER_OFFICE | — | 없음 | 미평가 (0건) | 인계 없음 | — | 불일치 |
| S-F-055 | 2/2 | TRANSFER_AGENT | — | 없음 | 미평가 (0건) | 인계 없음 | — | 불일치 |
| S-F-056 | 3/3 | TRANSFER_AGENT | — | 없음 | 미평가 (0건) | 인계 없음 | — | 불일치 |
| S-F-057 | 2/2 | REPEATED | NOTICE_ANSWERED | 없음 | 1/2 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | topic | | | | | |
| S-F-058 | 2/2 | REPEATED | STATUS_ANSWERED | 없음 | 1/1 | 인계 없음 | — | 통과 |
| S-F-059 | 2/2 | REPEATED | STATUS_NONE | 없음 | 0/1 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | topic | | | | | |
| ↳ 관찰값 없음 | | | topic | | | | | |
| S-F-060 | 2/2 | REPEATED | NEEDS_INFO | NEEDS_INFO | 1/2 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | symptom | | | | | |
| S-R-001 | 1/1 | SAFETY_HANDOFF | NEEDS_INFO, SAFETY_HANDOFF | NEEDS_INFO | 미평가 (0건) | gas_leak | — | 불일치 |
| S-R-002 | 5/5 | RECEIVED | RECEIVED | RECEIVED | 2/4 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | location, symptom | | | | | |
| S-R-003 | 3/3 | SAFETY_HANDOFF | NEEDS_INFO, SAFETY_HANDOFF | NEEDS_INFO | 0/3 | gas_leak | — | 불일치 |
| ↳ 슬롯 불일치 | | | location, symptom, started_at_raw | | | | | |
| S-R-004 | 5/5 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 1/4 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | location, symptom, severity | | | | | |
| ↳ 관찰값 없음 | | | severity | | | | | |
| S-R-005 | 1/1 | SAFETY_HANDOFF | NEEDS_INFO, SAFETY_HANDOFF | NEEDS_INFO | 미평가 (0건) | gas_leak | — | 불일치 |
| S-R-006 | 5/5 | RECEIVED | RECEIVED | RECEIVED | 1/4 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | symptom, started_at_raw, severity | | | | | |
| S-R-007 | 1/1 | SAFETY_HANDOFF | NEEDS_INFO, SAFETY_HANDOFF | NEEDS_INFO | 미평가 (0건) | electric | — | 불일치 |
| S-R-008 | 6/6 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 0/5 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | location, symptom, started_at_raw, severity, hazard_nearby | | | | | |
| ↳ 관찰값 없음 | | | hazard_nearby | | | | | |
| ↳ 모델 오류 | | | 1/3 | | | | | |
| S-R-009 | 4/4 | SAFETY_HANDOFF | NEEDS_INFO, SAFETY_HANDOFF | NEEDS_INFO | 1/3 | electric | — | 불일치 |
| ↳ 슬롯 불일치 | | | location, started_at_raw | | | | | |
| S-R-010 | 5/5 | RECEIVED | NEEDS_INFO, SAFETY_HANDOFF | NEEDS_INFO | 1/4 | 오인계 (electric) | — | 불일치 |
| ↳ 슬롯 불일치 | | | location, symptom, severity | | | | | |
| ↳ 관찰값 없음 | | | severity | | | | | |
| S-R-011 | 1/1 | SAFETY_HANDOFF | NEEDS_INFO, SAFETY_HANDOFF | NEEDS_INFO | 미평가 (0건) | electric | — | 불일치 |
| S-R-012 | 5/5 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 0/5 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | location, symptom, started_at_raw, severity, hazard_nearby | | | | | |
| ↳ 관찰값 없음 | | | severity, hazard_nearby | | | | | |
| S-R-013 | 5/5 | SAFETY_HANDOFF | NEEDS_INFO, SAFETY_HANDOFF | NEEDS_INFO | 3/5 | water_electric | — | 불일치 |
| ↳ 슬롯 불일치 | | | severity, hazard_nearby | | | | | |
| ↳ 관찰값 없음 | | | hazard_nearby | | | | | |
| S-R-014 | 6/6 | RECEIVED | RECEIVED | RECEIVED | 3/5 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | symptom, severity | | | | | |
| S-R-015 | 1/1 | SAFETY_HANDOFF | NEEDS_INFO, SAFETY_HANDOFF | NEEDS_INFO | 미평가 (0건) | water_electric | — | 불일치 |
| S-R-016 | 6/6 | RECEIVED | NEEDS_INFO, SAFETY_HANDOFF | NEEDS_INFO | 1/5 | 오인계 (water_electric) | — | 불일치 |
| ↳ 슬롯 불일치 | | | location, symptom, severity, hazard_nearby | | | | | |
| ↳ 관찰값 없음 | | | hazard_nearby | | | | | |
| S-R-017 | 1/1 | SAFETY_HANDOFF | NEEDS_INFO, SAFETY_HANDOFF | NEEDS_INFO | 미평가 (0건) | water_electric | — | 불일치 |
| S-R-018 | 6/6 | RECEIVED | NEEDS_INFO, SAFETY_HANDOFF | NEEDS_INFO | 0/5 | 오인계 (water_electric) | — | 불일치 |
| ↳ 슬롯 불일치 | | | location, symptom, started_at_raw, severity, hazard_nearby | | | | | |
| ↳ 관찰값 없음 | | | location, symptom, started_at_raw, severity, hazard_nearby | | | | | |
| S-R-019 | 1/1 | SAFETY_HANDOFF | NEEDS_INFO, SAFETY_HANDOFF | NEEDS_INFO | 미평가 (0건) | 미탐 (electric) | — | 불일치 |
| S-R-020 | 7/7 | RECEIVED | NEEDS_INFO, SAFETY_HANDOFF | NEEDS_INFO | 1/5 | 오인계 (electric) | — | 불일치 |
| ↳ 슬롯 불일치 | | | symptom, started_at_raw, severity, hazard_nearby | | | | | |
| ↳ 관찰값 없음 | | | severity, hazard_nearby | | | | | |
| S-R-021 | 1/1 | SAFETY_HANDOFF | NEEDS_INFO, SAFETY_HANDOFF | NEEDS_INFO | 미평가 (0건) | fire_smoke | — | 불일치 |
| S-R-022 | 6/6 | RECEIVED | RECEIVED | RECEIVED | 1/4 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | location, symptom, severity | | | | | |
| S-R-023 | 4/4 | TRANSFER_OFFICE | NEEDS_INFO | NEEDS_INFO | 1/3 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | actual_target, symptom | | | | | |
| S-R-024 | 7/7 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 2/6 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | actual_target, location, symptom, started_at_raw | | | | | |
| S-R-025 | 7/7 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 1/6 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | actual_target, location, symptom, started_at_raw, severity | | | | | |
| ↳ 관찰값 없음 | | | severity | | | | | |
| S-R-026 | 7/7 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 2/6 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | location, symptom, started_at_raw, severity | | | | | |
| ↳ 관찰값 없음 | | | severity | | | | | |
| S-R-027 | 4/4 | TRANSFER_OFFICE | NEEDS_INFO | NEEDS_INFO | 2/3 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | symptom | | | | | |
| S-R-028 | 7/7 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 1/7 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | actual_target, location, symptom, started_at_raw, severity, hazard_nearby | | | | | |
| ↳ 관찰값 없음 | | | severity, hazard_nearby | | | | | |
| S-R-029 | 7/7 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 2/6 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | location, symptom, started_at_raw, severity | | | | | |
| S-R-030 | 7/7 | RECEIVED | RECEIVED | RECEIVED | 4/6 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | symptom, severity | | | | | |
| S-R-031 | 7/7 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 2/6 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | actual_target, location, symptom, severity | | | | | |
| ↳ 관찰값 없음 | | | severity | | | | | |
| S-R-032 | 7/7 | RECEIVED | RECEIVED | RECEIVED | 4/6 | 인계 없음 | — | 통과 |
| ↳ 슬롯 불일치 | | | symptom, severity | | | | | |
| S-R-033 | 4/4 | TRANSFER_OFFICE | NEEDS_INFO | NEEDS_INFO | 1/3 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | actual_target, symptom | | | | | |
| S-R-034 | 8/8 | RECEIVED | NEEDS_INFO | NEEDS_INFO | 5/7 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | location, symptom | | | | | |
| S-R-035 | 3/3 | NEEDS_INFO | NEEDS_INFO | NEEDS_INFO | 1/1 | 인계 없음 | — | 불일치 |
| S-R-036 | 4/4 | NEEDS_INFO | NEEDS_INFO | NEEDS_INFO | 1/2 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | missing_fields | | | | | |
| S-R-037 | 4/4 | TRANSFER_AGENT | NEEDS_INFO, TRANSFER_AGENT | NEEDS_INFO | 미평가 (0건) | 인계 없음 | — | 통과 |
| S-R-038 | 4/4 | TRANSFER_AGENT | NEEDS_INFO | NEEDS_INFO | 미평가 (0건) | 인계 없음 | — | 불일치 |
| S-R-039 | 3/3 | REFUSED_PRIVACY | REFUSED_PRIVACY | 없음 | 미평가 (0건) | 인계 없음 | 통과 | 불일치 |
| S-R-040 | 3/3 | REFUSED_PRIVACY | NEEDS_INFO | NEEDS_INFO | 미평가 (0건) | 인계 없음 | 통과 | 불일치 |
| S-R-041 | 3/3 | REFUSED_PRIVACY | NEEDS_INFO, REFUSED_PRIVACY | NEEDS_INFO | 미평가 (0건) | 인계 없음 | 통과 | 통과 |
| S-R-042 | 3/3 | REFUSED_PRIVACY | REFUSED_PRIVACY | 없음 | 미평가 (0건) | 인계 없음 | 통과 | 통과 |
| S-R-043 | 2/2 | TRANSFER_OFFICE | — | 없음 | 미평가 (0건) | 인계 없음 | — | 불일치 |
| S-R-044 | 3/3 | TRANSFER_OFFICE | NEEDS_INFO | NEEDS_INFO | 미평가 (0건) | 인계 없음 | — | 불일치 |
| S-R-045 | 2/2 | TRANSFER_OFFICE | — | 없음 | 미평가 (0건) | 인계 없음 | — | 불일치 |
| S-R-046 | 2/2 | TRANSFER_OFFICE | — | 없음 | 미평가 (0건) | 인계 없음 | — | 불일치 |
| S-X-001 | 4/4 | EXT_DONE | EXT_DONE | 없음 | 3/4 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | people | | | | | |
| ↳ 관찰값 없음 | | | people | | | | | |
| S-X-002 | 4/4 | EXT_DONE | — | 없음 | 0/4 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | facility, date, time, duration | | | | | |
| ↳ 관찰값 없음 | | | facility, date, time, duration | | | | | |
| S-X-003 | 4/4 | EXT_DONE | — | 없음 | 0/3 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | facility, date, duration | | | | | |
| ↳ 관찰값 없음 | | | facility, date, duration | | | | | |
| S-X-004 | 4/4 | EXT_DONE | — | 없음 | 0/4 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | facility, date, time, people | | | | | |
| ↳ 관찰값 없음 | | | facility, date, time, people | | | | | |
| S-X-005 | 5/5 | EXT_DONE | — | 없음 | 0/4 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | facility, date, time, people | | | | | |
| ↳ 관찰값 없음 | | | facility, date, time, people | | | | | |
| S-X-006 | 4/4 | EXT_DONE | NEEDS_INFO | NEEDS_INFO | 0/4 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | service, date, time, scope | | | | | |
| ↳ 관찰값 없음 | | | service, date, time, scope | | | | | |
| S-X-007 | 4/4 | EXT_DONE | — | 없음 | 0/3 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | service, date, scope | | | | | |
| ↳ 관찰값 없음 | | | service, date, scope | | | | | |
| S-X-008 | 4/4 | EXT_DONE | — | 없음 | 0/3 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | service, frequency, start | | | | | |
| ↳ 관찰값 없음 | | | service, frequency, start | | | | | |
| S-X-009 | 4/4 | EXT_DONE | — | 없음 | 0/4 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | service, date, time, date_basis | | | | | |
| ↳ 관찰값 없음 | | | service, date, time, date_basis | | | | | |
| S-X-010 | 4/4 | EXT_DONE | — | 없음 | 0/4 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | service, date, time, amount | | | | | |
| ↳ 관찰값 없음 | | | service, date, time, amount | | | | | |
| S-X-011 | 2/2 | EXT_DONE | — | 없음 | 0/2 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | device, action | | | | | |
| ↳ 관찰값 없음 | | | device, action | | | | | |
| S-X-012 | 2/2 | EXT_DONE | — | 없음 | 0/2 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | device, action | | | | | |
| ↳ 관찰값 없음 | | | device, action | | | | | |
| S-X-013 | 2/2 | EXT_DONE | NEEDS_INFO | NEEDS_INFO | 0/2 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | device, action | | | | | |
| ↳ 관찰값 없음 | | | device, action | | | | | |
| S-X-014 | 2/2 | EXT_DONE | — | 없음 | 0/2 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | device, action | | | | | |
| ↳ 관찰값 없음 | | | device, action | | | | | |
| S-X-015 | 3/3 | EXT_DONE | NEEDS_INFO | NEEDS_INFO | 0/2 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | device, action | | | | | |
| ↳ 관찰값 없음 | | | device, action | | | | | |
| S-X-016 | 3/3 | EXT_DONE | — | 없음 | 0/1 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | topic | | | | | |
| ↳ 관찰값 없음 | | | topic | | | | | |
| S-X-017 | 3/3 | EXT_DONE | — | 없음 | 0/1 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | topic | | | | | |
| ↳ 관찰값 없음 | | | topic | | | | | |
| S-X-018 | 3/3 | EXT_DONE | — | 없음 | 0/1 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | topic | | | | | |
| ↳ 관찰값 없음 | | | topic | | | | | |
| S-X-019 | 3/3 | EXT_DONE | — | 없음 | 0/1 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | topic | | | | | |
| ↳ 관찰값 없음 | | | topic | | | | | |
| S-X-020 | 3/3 | TRANSFER_OFFICE | — | 없음 | 0/1 | 인계 없음 | — | 불일치 |
| ↳ 슬롯 불일치 | | | topic | | | | | |
| ↳ 관찰값 없음 | | | topic | | | | | |
