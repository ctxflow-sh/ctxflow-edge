# Política de copias de seguridad

Versión del documento: v1

Esta política define qué información se copia, con qué frecuencia y durante cuánto tiempo se conserva, para garantizar la recuperación de los sistemas de Altamira Logística S.L. ante fallos o incidentes.

## 1. Alcance

Se copian los servidores de aplicación, las bases de datos corporativas, los repositorios de documentos y la configuración de los servicios en la nube. Los portátiles no se copian de forma centralizada: la información de trabajo debe guardarse en los repositorios corporativos, que sí disponen de copia.

## 2. Frecuencia y objetivo de punto de recuperación

Las copias incrementales se realizan de forma automática y el objetivo de punto de recuperación, es decir, la máxima pérdida de datos admisible, es de 24 horas. Cada domingo se hace una copia completa. Las bases de datos transaccionales cuentan además con archivado continuo de registros de transacciones.

## 3. Retención

Las copias diarias se conservan durante 30 días. Las copias completas mensuales se conservan doce meses y las anuales cinco años, para cumplir con las obligaciones contables y mercantiles. Superados estos plazos, las copias se eliminan de forma segura y queda un registro de la eliminación.

## 4. Almacenamiento y cifrado

Las copias se cifran en origen y se almacenan en dos ubicaciones geográficamente separadas, una de ellas fuera de la infraestructura principal. Las claves de cifrado se guardan en un gestor de secretos distinto del utilizado por las aplicaciones, con acceso restringido a dos administradores.

## 5. Pruebas de restauración

Cada trimestre se restaura una muestra de sistemas críticos en un entorno aislado para comprobar la integridad y medir el tiempo de recuperación. Los resultados se documentan y las desviaciones se corrigen con un plan de acción. Una copia que no se ha probado no se considera válida.

## 6. Solicitudes de restauración

Las personas pueden solicitar la restauración de ficheros eliminados por error mediante ticket. Tecnología responde en un día laborable y restaura el contenido dentro del periodo de retención. Las restauraciones de información restringida requieren aprobación del propietario de los datos.
