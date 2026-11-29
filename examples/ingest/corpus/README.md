# Corpus: Altamira Logística S.L. (fictional)

Internal policies in Spanish, with three versions of the same corpus. All content is invented.
Relative paths are identical across `v1/`, `v2/`, `v3/`. In the reference pipeline `source_id` was the path
without extension or version (for example `politicas/vacaciones`); the ctxflow extras keep the
extension (`politicas/vacaciones.md`), see `../RESULTS.md`. `.pdf` and `.docx` files were built by a script (not included here); the Markdown files
were edited by hand.

## Documents by version

| source_id | Format | v1 | v2 | v3 |
|---|---|---|---|---|
| `politicas/vacaciones` | md | 22 días laborables; sin días extra; solicitud con 15 días | **25 días**; +2 días tras 5 años de antigüedad | igual que v2, salvo **antelación de solicitud 10 días** |
| `politicas/viajes-y-gastos` | pdf | gastos sin justificante hasta **50 euros**/día | hasta **80 euros**/día | igual que v2 |
| `politicas/teletrabajo` | docx | hasta **2 días**/semana | igual | hasta **3 días**/semana |
| `politicas/seguridad-informacion` | md | contraseña mínima **10** caracteres; rotación cada 90 días; MFA para acceso remoto y administradores | igual | mínimo **14** caracteres; **sin rotación**; MFA para **todos** los accesos |
| `politicas/coche-empresa` | md | 25.000 km/año; cuota 85 euros | igual | **BORRADO** |
| `rrhh/onboarding` | md | periodo de prueba 6 meses | igual | igual |
| `rrhh/evaluacion-desempeno` | md | escala de 5 niveles | igual | igual |
| `rrhh/formacion` | md | presupuesto **800 euros**/año; sin ayuda de idiomas | **1.200 euros**; ayuda idiomas 50 % | igual que v2 |
| `it/soporte-incidencias` | md | respuesta crítica **4 h**; alta **1 día laborable** | crítica **2 h**; alta **8 h laborables** | igual que v2 |
| `it/equipos-y-dispositivos` | md | renovación de portátil cada 4 años | igual | igual |
| `it/copias-de-seguridad` | md | retención diaria **30 días**; RPO **24 h** | retención 30 días; RPO **12 h** | retención **60 días**; RPO 12 h |
| `compliance/canal-etico` | md | **NO EXISTE** | **NUEVO**: acuse de recibo 7 días naturales; resolución 3 meses | igual que v2 |
| `compliance/proteccion-datos` | md | notificación de brechas 72 h | igual | igual |
| `operaciones/compras-proveedores` | md | segundo firmante por encima de **3.000 euros** | por encima de **5.000 euros** | igual que v2 |
| `operaciones/atencion-cliente` | md | horario 9:00-18:00; primera respuesta 24 h | igual | igual |

## Summary of changes

- v1 -> v2: changed `vacaciones`, `viajes-y-gastos`, `formacion`, `soporte-incidencias`,
  `copias-de-seguridad` (RPO), `compras-proveedores`; new `canal-etico`.
- v2 -> v3: changed `vacaciones` (plazo), `teletrabajo`, `seguridad-informacion`,
  `copias-de-seguridad` (retención); deleted `coche-empresa`.
- Unchanged in all versions (control group for ID stability): `onboarding`,
  `evaluacion-desempeno`, `equipos-y-dispositivos`, `proteccion-datos`, `atencion-cliente`.
- Counts: v1 has 14 documents, v2 has 15, v3 has 14.

## Questions whose answer depends on the version

- Días de vacaciones al año: 22 (v1) -> 25 (v2, v3).
- Gasto sin justificante: 50 euros (v1) -> 80 euros (v2, v3).
- Días de teletrabajo por semana: 2 (v1, v2) -> 3 (v3).
- Longitud mínima de contraseña: 10 (v1, v2) -> 14 (v3).
- Presupuesto de formación: 800 euros (v1) -> 1.200 euros (v2, v3).
- Respuesta a incidencia crítica: 4 h (v1) -> 2 h (v2, v3).
- Firma adicional en compras: 3.000 euros (v1) -> 5.000 euros (v2, v3).
- Retención de copias diarias: 30 días (v1, v2) -> 60 días (v3).
- Canal ético: no existe en v1; existe en v2, v3.
- Vehículo de empresa: existe en v1, v2; documento retirado en v3 (stale-context probe).

## Regla de versiones

Cada documento lleva la línea "Versión del documento: vN" con la versión de su **última revisión real**.
Si un documento no cambia entre versiones, el fichero de la versión nueva es una copia exacta de la anterior (mismo sha256).
Así el hash de fuente (C1/C6) solo cambia cuando cambia el contenido, y `stale_context` no da falsos positivos.
