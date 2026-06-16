from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Source:
    source_id: int | None = None
    source_type: str = 'tg'
    handle: str | None = None
    url: str | None = None
    title: str = ''
    enabled: bool = True


def default_sources() -> list[Source]:
    return [
        Source(source_type='tg', handle='@freelansim_ru', title='Хабр Фриланс', enabled=True),
        Source(source_type='tg', handle='@apibot_tg', title='BotAPI [Фриланс]', enabled=True),
        Source(source_type='tg', handle='@digitaltender', title='DIGITAL Tender', enabled=True),
        Source(source_type='tg', handle='@freelancetaverna', title='Фриланс Таверна', enabled=True),
        Source(source_type='tg', handle='@frilans', title='Фриланс | Удаленная работа', enabled=True),
        Source(source_type='tg', handle='@job_developer', title='Фриланс для разработчиков', enabled=True),
        Source(source_type='tg', handle='@search_techspec', title='Ищу Техспец', enabled=True),
        Source(source_type='tg', handle='@search_zakaz', title='Ищу Заказы', enabled=True),
        Source(source_type='tg', handle='@FreeVacanciesIT', title='IT Фриланс | Вакансии', enabled=True),
        Source(source_type='tg', handle='@freelance_dev_work', title='Kwork разработка и IT', enabled=True),
        Source(source_type='tg', handle='@do_it_order', title='Do IT - фриланс заказы', enabled=True),
        Source(source_type='tg', handle='@pixeltechspec', title='Pixel | Заказы для Тех-спецов', enabled=True),
        Source(source_type='tg', handle='@webfrl', title='Web Freelance', enabled=True),
        Source(source_type='tg', handle='@workayte', title='Работа в ИТ', enabled=True),
        Source(source_type='tg', handle='@FreelancehuntProjects', title='Freelancehunt Projects', enabled=True),
    ]
